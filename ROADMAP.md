# ROADMAP — execution checklist

Working checklist for all remaining work. Items get checked off in the
commits that complete them; anything descoped gets struck through with a
one-line reason, not silently deleted. Design rationale lives in
TECHNICAL_DESIGN.md; this file is the *what and in which order*.

Status snapshot: v0.16 — **Market breadth regime fields complete**
2026-07-12 (ROADMAP §C, LITERATURE.md §9) — `pct_above_200dma` and
`pct_at_20d_high`, computed from the universe itself with no external
data feed, and a new `breadth` DSL condition ("market breadth
positive" → pct_above_200dma ≥ 50) usable everywhere a condition can
be: screening, evidence trails, and the backtester (a vectorized
`compute_breadth_series`/`_vec_breadth` path, verified byte-exact
against the row-by-row evaluator — not stride-approximated, since
breadth is cheap to compute exactly). Deliberately shipped as a
standalone gap-fill, decoupled from the nse_full-vs-nifty500 preset
backtest comparison it was originally paired with in the ROADMAP §C
sequencing — that comparison stays blocked on pre-registered hypotheses
(the point of pre-registering is writing the prediction down before
running the analysis), so building the tool wasn't held hostage to a
human prerequisite. Also shipped this session: two-tier cohort
deletion (v0.15.2) — a forward cohort past its entry bar is now
tombstoned with a required reason and counted on the scorecard rather
than hard-deleted, closing a survivorship-bias gap in v0.15.1's
original plain-delete.

**v0.15** — **Item 17 (cohort replay & performance
engine) complete** 2026-07-11 — a cohort can now be created as of ANY
historical date (`as_of`, resolved leniently to the trading day at or
before it, validated to leave ≥1 later bar) instead of only "starting
now," and every cohort — replay or forward — gets a full performance
panel (`screener/cohort_perf.py`, pure functions, no code duplicated
from Item 16's baseline/entry-convention machinery): cumulative
return gross/net, excess vs. the same-entry-date universe baseline
and vs. Nifty, annualised vol, max drawdown with peak/trough dates
(cohort-level AND per-symbol), hit rates, weighted contributors, and
an equity curve (cohort/baseline/Nifty, indexed to 100 at entry) for
an arbitrary window (`end_date`, clamped to the latest bar, resolved
leniently on non-trading days) — Sharpe reported only ≥60 bars, an
honest "window too short" otherwise. The integrity wall is the
headline: a replay cohort (any explicit `as_of`) is in-sample by
construction — mode is derived server-side, not a field a caller can
set — and is walled out of the OOS scorecard into its own
clearly-labelled block, verified by a dedicated test. Three surfaces:
UI ("track these matches"/"track this portfolio" now thread the
screen's own as-of date through automatically, so replaying is the
natural result of tracking an as-of screen — no separate control
needed; a Cohorts detail view gained a REPLAY badge, an equity-curve
chart, the metrics panel, and an evaluate-to date control), CLI
(`cohort create --as-of`, `cohort perf <id> [--end]`), and API
(`as_of` on `POST /api/cohorts`, `GET /api/cohorts/{id}/performance`).
33 new tests (21 core + 8 API + 4 follow-up), 313 total, all green.
One real bug caught via live Playwright testing, not unit tests: the
initial (default-window) performance fetch and a later
"evaluate-to-a-different-date" fetch could race, and the slower one —
whichever it was — would land last and silently overwrite the newer
result; fixed by capturing the requested end-date at fetch-start and
discarding the response if it no longer matches current UI state
before applying it. Two gaps found via post-implementation spec review
before shipping (own max-drawdown and weighted contribution were
missing from the per-symbol row; the survivorship note was defined but
never actually attached to any API/CLI/UI surface) — both closed and
covered by new tests rather than left as silent scope-narrowing.

**v0.14** — **Item 16 (cohort tracker, walk-forward
out-of-sample filter validation) complete** 2026-07-11 —
`screener/cohorts.py` freezes a cohort of matches (or a sized
allocation) at signal time and tracks it forward at the exact same
horizons/baseline/entry convention as the Item-14 backtester
(`backtest.compute_baseline()` is shared, not reimplemented), with
nothing ever dropped — a symbol that delists or gets suspended before
a milestone is flagged stale and carries its last close forward
instead of quietly exiting the sample, which is the specific bias a
forward tracker exists to avoid. Dates are frozen, never prices, so
returns recomputed on every read are invariant to retroactive
split/bonus adjustments (verified by a dedicated halve-the-series
test, not just asserted). Milestones (5/20/60 bars) freeze permanently
into the record the first time they're reached; a live "current"
mark-to-market view is always available separately and never stored.
A per-spec scorecard aggregates cohorts into OOS mean/median/hit-rate
per horizon side by side with the most recent logged IS backtest for
the same spec_hash *and* universe (a real gap caught while building
this: the backtest log had no universe field, so the same spec_hash
run on two universes could silently cross-pair — fixed and
regression-tested), suppressing the mean below 20 tracked names rather
than printing a falsely-confident number. Three surfaces: web UI
("track these matches" / "track this portfolio" buttons, a Cohorts tab
with an active-cohorts list, per-symbol detail with click-to-chart
entry markers, and a scorecard view), a CLI (`cohort create/list/show`,
`scorecard`), and the API. 22 tests (exceeds the ≥14 target); two real
bugs also fixed along the way — `tests/test_evaluator.py` was
unconditionally writing every `/api/screen` test call to the real
`data/screen_log.jsonl` (no isolation fixture existed for it), and the
CLI's own `screen` command never logged at all, silently breaking
`cohort create --from-last-screen` for CLI-only workflows; both fixed
and a `data/*/*.jsonl` gitignore gap (per-universe cohort stores were
untracked-but-not-ignored) closed alongside. Cohorts seeded from all
four named presets (`support_50ema_uptrend`, `momentum_12_1_leaders`,
`minervini_stage2`, `flat_base_52w`) on both `nifty500` and `nse_full`
per the sequencing plan, so early milestones mature ahead of the
bhavcopy cutover.

**v0.7 track complete** (Items 5 and 6);
**Item 9 (evidence-based strategy presets) complete**; **Item 10
(portfolio allocation engine) complete**; **Item 11 (UI professional
redesign) shipped in part** — the sidebar layout restructure is
explicitly deferred by decision, everything else done; **Item 14
(screen backtester) complete** — Item 3 (bhavcopy cutover) now unparked
per Item 14's spec note, still calendar-gated on its own evidence
window; **Item 15 Phase A (universe registry) complete** 2026-07-10 —
three universes registered (`nifty500`, `nse_full` 2,047 symbols,
`nse_etf` 36 curated broad equity-index ETFs), `--universe` CLI
threading, a webapp universe selector, the hard memory gate measured
and passed (782 MB, no architecture change needed), a sector-data-gap
warning (loud, not a silent zero-match), and preset `universes` tags
computed from spec content. Point-in-time index membership (Phase B)
remains gated on data-source archaeology.
Data layer live-verified (500/500), 21-condition DSL (incl. sector
filters & cross-sectional relative strength, gap, atr_pct_percentile),
patterns, 26 built-in presets (all evidence-annotated, see
LITERATURE.md) + unlimited saved custom screens, web UI with
evidence trails, sparklines, as-of replay, screen log, CSV export,
recent-screens replay, data-quality badges, config-hash footer,
screen diff, full chart modal, watchlist, multi-screen dashboard,
sortable/filterable results, evidence tags on the preset picker.
NSE bhavcopy data layer v2 built and validated, running side-by-side
(2-week evidence clock started 2026-07-05); not cut over, nothing
reads from it yet. Portfolio allocation engine (`allocate.py`,
`/api/allocate`, an "Allocate" UI panel) sizes any result set into
integer-share positions via fixed-fractional risk, inverse-volatility,
or equal weight, with per-position/sector/aggregate-capital caps — the
aggregate-capital cap was a real gap caught only via live 500-symbol
testing, fixed and regression-tested before shipping. UI split into
`app.css`/`app.js`/`index.html` with a documented design-token system,
a verified accessibility floor (keyboard-operable end to end, WCAG AA
contrast), toasts, print/report mode, and a committed Playwright
visual-regression baseline (`web/visual/`). The screen backtester
(`screener/backtest.py`, `/api/backtest`, a "🧪 backtest" UI panel, and
a `backtest` CLI command) turns any DSL spec into an event study vs. a
same-date universe baseline — cooldown-deduped events, entry at
open[t+1], gross/net costs, date-level block bootstrap, a <30-event
suppression floor, an auto-detected one-at-a-time sensitivity grid, and
a survivorship caveat on every surface. Vectorized for the cheap
condition types; the expensive ones (S/R, Bollinger squeeze,
cross-sectional percentiles) use a `stride=20` date grid — raised from
the originally-planned 5 after live measurement showed 5 took 6-15
minutes per condition against the real 500-symbol store. The universe
registry (`screener/universes.py`) turns "which symbols/store/benchmark"
into a config entry rather than hardcoded paths — `nifty500` (migrated
from a flat `data/` layout into `data/nifty500/` via an idempotent
one-time move), `nse_full` (all 2,047 NSE EQ-series symbols, backfilled
live over the existing yfinance pipeline — no new adjustment-correctness
code), and `nse_etf` (36 curated broad domestic equity-index ETFs —
NSE's own ETF listing turned out too inconsistently classified to
auto-derive this list reliably, checked live before committing to an
approach), each with its own liquidity gate and survivorship note,
selectable from a webapp header dropdown or `--universe` on the CLI.
Memory gate measured and passed (782 MB peak RSS with panels resident
for both larger universes simultaneously, vs. a 4 GB target) — no
on-demand/LRU rearchitecture needed. A universe with no sector/industry
data (nse_full, nse_etf) now warns loudly on a sector-based screen
instead of silently returning zero matches, and the preset dropdown
filters itself to what's applicable on the active universe. 334 tests
green, no known failures — `tests/conftest.py` makes the suite hermetic
(forces demo mode, and isolates every webapp log/store file to a
per-test tmp path, so it passes identically in CI and on a dev machine
that has already run `backfill`, without ever touching real `data/`).
Next up: the nse_full-vs-nifty500 preset backtest comparison (needs
Rohit's pre-registered hypotheses first — breadth fields themselves are
done, see status snapshot above), point-in-time index membership
(Item 15 Phase B, gated on data-source archaeology), the deferred
sidebar layout restructure, the preset evidence loop-closure (Item
14's own follow-on, now also fed by Items 16/17's OOS/replay
scorecards), or Item 3's bhavcopy cutover once its evidence window
closes.

---

---

## SEQUENCING — updated 2026-12-06 (cohort-creation gap closed, Item 25)

**Item 22 landed in full** (2026-08-28): state audit (found+fixed the
silent date-gap bug), cutover verdict N=18 clean (execution held for
its own go-ahead, design recorded), delivery screening decoupled and
shipped, sidebar DONE (last original UI box), catch-up review drafted
— first 20-bar OOS numbers on record: 8/9 combos positive excess, all
insufficient_evidence at 46/90 days, exactly as the protocol expects.

**Items 23+24 landed in full** (2026-08-31): the `verify`
date-continuity check (v0.20.3's bug class now permanently detectable,
live-verified — a genuine gap on AEGISLOG hand-traced to a real NSE
special Saturday session, not a false positive); the `info_discreteness`
field + `continuous_momentum` preset (no new condition type, same
`compare`-reuse pattern as delivery screening; one explainer piece
scoped down and recorded, not silently dropped); the pre-registered
backtest hypothesis run and **REJECTED on both universes** — recorded
plainly in both presets' evidence objects, nothing archived on one
in-sample result. Item 24's cohort-refresh bullet was already done as
of Item 22 §A (58ea3b4), before Items 23+24's own patch was drafted.

**Nothing left open from either Claude Code session's queue.** §C
sign-off done 2026-12-06 (REVIEW_LOG.md's 08-28 entry, signed).
**Rohit's decisions pending:** cutover execution go-ahead;
comparison-run hypotheses doc; 15-B membership archaeology.

**Clocks read 2026-12-06 — both matured, neither closes the gate.**
146/90 days now comfortably clears the time floor on all 9 tracked
combos; 60-bar OOS numbers exist for the first time. **Still all
insufficient_evidence — a different, structural reason than before:**
cohort count (1-3 per combo) is the active constraint, not elapsed
time, and nothing has run `cohort create` on these specs since the
07-13 seeding batch (~5 months). **This protocol cannot mature past
insufficient_evidence under the current operating pattern** — time
alone will never satisfy the signed ≥6-cohorts floor. New
REVIEW_LOG.md entry drafted with the full 60-bar table — 7/9 combos
positive, 6 of those at 100% hit rate, read as the same single-
market-snapshot regime effect the 08-28 entry flagged at 20 bars, now
more pronounced, not 9 independent edges. **DRAFT — pending Rohit
confirmation**, same ritual as before.

**Item 25 landed same day:** found the structural cause behind the
"can't mature past insufficient_evidence" finding above — only 5 of
33 active presets had ever had a forward cohort at all; the other 28
(every Link preset, every sector/RS preset, both presets from the
Item 22/23 session) had zero OOS tracking, an oversight not a
decision. Seeded a forward cohort for every active preset × valid
universe: 77 created (95 attempted, 18 legitimately 0-matched, 0
errors), all `pending` until the next `update` resolves their entry
bar — expected, not a bug. Monthly recurring cadence established
(ROADMAP §12) so the gap can't silently reopen the way the original
July batch did for five months.

---

## 0. One-time setup & validation

- [x] **Push to GitHub** — single permanent working folder, retire the
      `_v1`-style folder copies. Done 2026-07-05: stray `latest` remote
      (pointing at a sibling folder copy, `nse_screener4`) removed,
      pending commit pushed to `origin/main`.
- [x] **Fix commit author** — used a `.mailmap` (non-destructive: remaps
      display identity without rewriting already-pushed history or
      force-pushing) plus fixed local `git config user.name/email` for
      future commits, instead of `--amend --reset-author`.
- [x] **Classify the 6 jump bars** — `verify --jumps`. 3 confirmed
      genuine demergers via public news (ABFRL — Aditya Birla Lifestyle
      Brands spin-off, record date 2025-05-22; TMPV — Tata Motors CV/PV
      split, 2025-10-14; VEDL — Vedanta 5-way demerger, 2026-04-30). The
      other 3 (CGCL, GPIL, MOTILALOFS) are **not** simple unadjusted
      splits — refetching returned byte-identical data. Their ratios
      match real 2024 corporate actions almost exactly, but the jump
      lands on 2024-01-01 for all three, months before the true record
      dates (Mar/Jun/Oct 2024) — a yfinance/Yahoo adjustment-splice bug,
      documented as a known caveat in TECHNICAL_DESIGN.md §4. Not
      currently affecting live screens (252-bar lookback as of
      2026-07-03 only reaches back to 2025-06-30) but would corrupt
      historical as-of replays dated in that window for those 3 symbols.
- [x] **Calibrate `support_at_ma` tolerance** — ran the flagship preset
      (`support_50ema_uptrend`) across 4 as-of dates (2026-04-01,
      2026-05-01, 2026-06-01, 2026-07-03), 3 matches each. Decision:
      **keep 1.5%/3 bars** for now — recorded in TECHNICAL_DESIGN.md §6.
      Revisit with a larger sample if near-miss lists suggest the
      tolerance is too tight/loose in practice.

Deferred from this item — see §6 below: **live golden-query harness
run** (`python -m tests.golden_harness`, needs `ANTHROPIC_API_KEY`,
unavailable in the current dev environment).

## 1. Item 2 — Sector filters & cross-sectional relative strength ✅ done 2026-07-05

The one structural change: a **cross-sectional pre-pass** computed over
the whole universe per date, cached like the benchmark. Everything else
hangs off it.

- [x] **`screener/cross_section.py`** — per-date universe-wide table:
      RS percentile of each stock (63-bar return rank, configurable
      window), equal-weight sector aggregate returns, sector momentum
      ranks. Computed lazily from panels, cached in-process keyed by
      (id(panels), as_of, window); no disk state. Pure function
      panels→DataFrame; deterministic; NaN-safe (thin-history symbols
      excluded from ranks via pandas' `rank(na_option="keep")`, never
      defaulted to 0th/100th percentile).
- [x] **DSL: `sector` condition** — `{"type":"sector","in":[…]}` matching
      the universe file's industry column (20 exact strings in
      `dsl.KNOWN_SECTORS`; validation rejects unknown names with the
      list of valid ones). `evaluate_symbol`/`run_screen` gained
      `symbol`/`sector_by_symbol` params (threaded through like
      benchmark; both default `None`, so existing call sites are
      unchanged).
- [x] **DSL: `rs_percentile` condition** —
      `{"type":"rs_percentile","window":63,"op":">=","value":80}`.
      Percentile among symbols with sufficient history on the as-of date.
- [x] **DSL: `sector_rank` condition** —
      `{"type":"sector_rank","window":63,"top":3}` (or `"bottom":3`, a
      small symmetric extension beyond the literal spec, needed for the
      lagging-sector preset — mutually exclusive, validated the same way
      as trend up/down). Equal-weight construction documented in
      TECHNICAL_DESIGN.md §6a (no cap weights available).
- [x] **Historical as-of correctness** — verified by a dedicated
      look-ahead test: two sectors whose relative performance flips
      between an early as-of date and "latest" rank in opposite order at
      each date (`TestCrossSection.test_no_lookahead`).
- [x] **Explainers** — `_ex_rs_percentile` (return, percentile, cutoff),
      `_ex_sector_rank` (sector, rank, top-3 leaders with returns),
      `_ex_sector` (stock's industry string).
- [x] **Parser vocabulary** — sector short-forms ("IT" → Information
      Technology, "pharma" → Healthcare, etc.), "RS above N", "market
      leaders"/"top sector", "lagging sector". Refuses when a sector
      adjective doesn't clearly match one of the 20 allowed strings.
- [x] **Presets** — `sector_leader_pullback` (top-3 sector +
      support_at_ma), `rs_leader_near_high` (RS≥80 near 52w high),
      `lagging_sector_bounce` (bottom-3 sector + hammer, clearly labelled
      contrarian). 17 presets total.
- [x] **Golden fixtures** — 4 new (IT-sector uptrend, RS-above-80 near
      52w high, market-leaders sector_rank, and an unknown-sector
      refusal). 14 → 18 fixtures.
- [x] **Tests** — synthetic 3-sector/9-symbol universe with engineered
      momentum dispersion + a thin-history symbol; 14 new tests
      (`TestCrossSection`, `TestSectorConditions`, plus 3 DSL validation
      tests). Suite: 50 → 64, all green except the 3 pre-existing
      local-environment failures noted in Item 0 (unrelated).
- [x] **Docs** — DSL table + new §6a in TECHNICAL_DESIGN.md, README vocab
      rows, changelog 0.6.
- [x] **Perf check** — measured on the live 500-symbol/5y store: a
      screen using `sector_rank`+`rs_percentile` (cold cache) was not
      measurably slower than a plain screen (both ~0.2s) — well under
      the 5s budget.

## 2. Item 3 — NSE bhavcopy migration (data layer v2) — build done 2026-07-05, evidence clock RESET 2026-07-20

Deliberately after Item 2. Run side-by-side with yfinance; cut over only
on evidence. **The original "2-week clock" (started 2026-07-05) never
actually accumulated 2 weeks of evidence** — `bhavcopy-update` is a
manual command and was run exactly once before the collection gap was
caught 2026-07-20 (real data sat frozen at 6 days, 06-25→07-03). Do not
trust a calendar-time claim about this evidence window without checking
`data/bhavcopy_prices.parquet`'s actual date range directly.

- [x] **`screener/bhavcopy.py`** — daily bhavcopy download (retry,
      weekend/holiday-aware via 404-as-skip), parse to the store schema,
      EQ series filter. Source turned out to be the single
      `sec_bhavdata_full_DDMMYYYY.csv` file (OHLCV + delivery % together
      — confirmed against a live fetch, not the originally-assumed
      separate UDiFF zip + delivery file). Acceptance met: one real
      day (2026-07-03) matched all 500 Nifty 500 yfinance closes to
      ~1e-6% (floating-point noise only).
- [x] **Delivery % ingestion** — `delivery_pct` column comes free from
      `sec_bhavdata_full`; present in `data/bhavcopy_prices.parquet`.
      Not yet threaded into the main indicator panels/DSL — deliberately
      deferred with the `delivery` condition below (only after cutover).
- [x] **Corporate-actions pipeline** — `fetch_corporate_actions()` (NSE's
      `/api/corporates-corporateActions`, needs a cookie warm-up GET
      first) + `parse_adjustment_factor()`, regexes built from real
      fetched subject lines ("Bonus X:Y", "Face Value Split ... From
      Rs.../ To Rs..."), dividends excluded by construction.
      `build_adjustment_factors()`/`apply_adjustments()` compound
      correctly backward in time (regression-tested — an oldest-first
      application order was caught as a bug during implementation and
      fixed before it shipped). CGCL's two 2024 actions (1:1 bonus ×
      2→1 split = 0.25 combined factor) reproduce the real jump ratio
      found in Item 0's jump-bar investigation almost exactly.
- [x] **Cross-source consistency check in `verify`** — `verify.
      check_cross_source`, folded into `python -m screener.cli verify`
      automatically. First real day of side-by-side data (2026-07-03,
      only one overlapping date so far): 45/3,000 bars over 0.5%,
      described as a "constant per-symbol gap" — but with one date per
      symbol that claim was untestable, not verified. **Corrected
      2026-07-20** after resuming `bhavcopy-update` (16 real trading
      days now overlapping, 7,986 bars): 382 over threshold across 39
      symbols, but the true shape is a smooth decay from 39 symbols on
      the oldest date to 0 on the most recent — the signature of
      yfinance's dividend-inclusive `auto_adjust` vs. bhavcopy's raw +
      splits/bonuses-only pipeline (§4a), **directly confirmed** by
      cross-referencing `fetch_corporate_actions()` (all 8
      largest-divergence symbols have a real dividend ex-date inside
      the window, lining up exactly with each one's decay pattern) —
      not a new problem, a known convention difference finally measured
      with enough real data to see its actual shape.
- [x] **Delivery % screening** — done 2026-08-28 (ROADMAP Item 22),
      **decoupled from cutover** (superseding the "only after cutover"
      gate this line originally stated — `delivery_pct` only needs the
      bhavcopy store to exist, not which store is primary). No
      dedicated `delivery` condition type: `compare`/`range` already
      handle any field generically, so this shipped as new panel
      fields (`delivery_pct`/`delivery_pct_avg_20`/`delivery_ratio` —
      `indicators.py`) + parser vocabulary ("high delivery", "delivery
      spike") + the `accumulation_delivery` preset (volume spike +
      delivery ≥ 60%, practitioner-tagged). Panel cache
      `SCHEMA_VERSION` 1→2, invalidation now also tracks
      `bhavcopy_prices.parquet`'s mtime. 9 new tests, live-verified
      against the real store (86 matches on delivery≥60% as of
      2026-08-27 — bhavcopy lags yfinance by one trading day, so
      `--as-of latest` legitimately shows 0 until the next
      `bhavcopy-update`). See TECHNICAL_DESIGN.md §4a.
- [ ] **Cutover** — config flag flips primary source; yfinance demoted
      to fallback; README/runbook updated. Blocked on a real
      continuous evidence window accumulating from the 2026-07-20
      restart (the reassuring dividend-decay finding above informs the
      eventual verdict but doesn't substitute for it) — **verdict is
      Rohit's call**, not to be made unilaterally on this analysis.
      **Evidence counter computed 2026-08-28 (see ROADMAP Item 22):
      N = 18 continuous trading days (2026-08-03 → 2026-08-26, full
      500/500 overlap each day, bad-bar count decaying smoothly
      42 → 3, no anomalous jumps) — clears the proposed ≥10-day
      threshold.** This count deliberately excludes 07-20→07-30 and
      the 07-31 outlier (43 bad bars against a smoothly-decaying
      11 the day before — traced to that session's own gap-remediation
      re-fetch overwriting 07-31's yfinance close via
      `drop_duplicates(keep="last")`, not a real cross-source break;
      yfinance's `auto_adjust` closes can shift slightly on re-query
      as later-declared dividends fold back into the adjustment
      factor, the same known mechanism as §4a's decay finding) and
      08-27 (only 318/500 yfinance rows present — a yfinance-side
      fetch incompleteness for that day, confirmed against bhavcopy's
      own full 2,623-row exchange-wide coverage for the same date —
      not a divergence problem). **Rohit confirmed this
      "consistent-with-known-decay" reading** (vs. a stricter
      zero-bad-bars-on-any-day reading, which no day in the window
      satisfies) as the basis for the count. **Decision on this
      session's call: record the verdict only — the config flip
      itself, plus the `delivery` condition/vocabulary/preset/risk-log
      chain below, stay deliberately deferred as separate, explicitly
      scoped follow-up work, not bundled into today's session.**
      **Design recorded 2026-08-28 (ROADMAP Item 22 §B), execution
      needs its own separate go-ahead — this is the mechanism, not the
      decision to flip it:**
      - **What "cutover" actually requires.** bhavcopy's prices are
        **unadjusted** (raw as-traded); the current yfinance store is
        `auto_adjust=True` (splits/bonuses/dividends folded in).
        `bhavcopy.apply_adjustments()` already exists and is tested
        but isn't wired into any read path — the adjustment step, not
        a schema mismatch, is the real work here (column names/types
        already match; `verify.check_cross_source` already merges the
        two frames cleanly on `symbol,date`).
      - **Config toggle.** One new `PRIMARY_SOURCE = "yfinance"`
        (default, unchanged behavior) `| "bhavcopy"` constant added to
        `screener/config.py`'s `_OVERRIDABLE` tuple — same mechanism
        every other tunable already uses, so it's automatically
        picked up by `config_local.toml` and `config_hash()`'s
        reproducibility hash for free.
      - **Read path.** A new `data_ingest.load_prices(universe_id)` (or
        similar) that, when `PRIMARY_SOURCE == "bhavcopy"`, loads
        `bhavcopy_prices.parquet`, runs `apply_adjustments()`, and
        falls back to the yfinance store for any (symbol, date-range)
        bhavcopy doesn't yet cover (newer-ish symbols, or the
        pre-07-20 history a restarted evidence clock can't backfill);
        else loads the yfinance store exactly as today. Every current
        call site reading `config.price_store(...)` directly would
        need to go through this function instead — a grep-and-replace-
        shaped change, but each call site needs individually
        confirming it still behaves identically with the flag at its
        default before anything is flipped.
      - **Rollback story.** Flag defaults to `yfinance`, so shipping
        the plumbing itself is a no-behavior-change commit; flipping
        the default (or setting it via `config_local.toml`) is the
        actual cutover, and is trivially reversible (flip it back) if
        something's wrong post-flip.
      - **Not decided here:** whether the fallback should also flow
        the other way (bhavcopy-primary-with-yfinance-fallback vs.
        requiring bhavcopy to fully backfill history first) — a call
        for the actual build step, informed by whatever bhavcopy's
        history depth looks like by then.
      - README/runbook update and the risk-log "cutover executed" note
        (the risk-log entry itself already exists, below) land with
        the actual flip, not before.
- [x] **Risk log** — NSE format changes are the known recurring hazard;
      keep parser tolerant and fail loud with the file snippet in the
      error. Written up in TECHNICAL_DESIGN.md §4a 2026-07-20: existing
      mitigations (loud-fail on non-404 fetch errors, `None`-not-guessed
      on unparseable corporate-action subject lines, full audit record
      of every action including unparsed ones) plus the still-open gap
      (no dedicated format-*change* alert — today a break would surface
      as a fetch exception or `verify`'s existing jump-bar smell test,
      not a purpose-built signal).
- [x] **Nightly cron** — `bhavcopy-update` is still a manual *command*
      (no code change needed to run it), but is now documented alongside
      `update` in the nightly cron line (README, TECHNICAL_DESIGN §11)
      — closing the exact gap that let evidence collection lapse
      silently for two weeks once already. Actually adding it to a real
      crontab is an operational step for whoever runs the nightly job,
      same as the rest of that line.

## 3. Screen backtesting — UNPARKED 2026-07-06 → spec in Item 14

Unpark criteria met: Items 1–2 done, and v0.10's allocation engine means
real capital is sized off these screens — historical edge is now the
blocking question. Full specification with acceptance criteria: Item 14.

## 4. Small backlog (slip in anywhere, one commit each) — cleared 2026-07-05

- [x] UI: "Recent screens" panel fed by `/api/log` (replay any past run
      with one click — spec + as-of restore). Caches the fetched log and
      refetches only when a new screen completes — an earlier version
      cached forever and went stale after the first run; caught and
      fixed via live browser testing (Playwright driver against the
      real server, not just unit tests).
- [x] UI: CSV export button on results (server already computes rows).
      Client-side generation from the already-fetched JSON — no
      dedicated export endpoint needed.
- [x] UI: near-miss toggle (hide/show) and match-count cap for huge
      result sets. Matches capped at 100 in the payload (`stats.matched`
      still reports the true total); a note explains the cap when active.
- [x] CLI: `screen --as-of YYYY-MM-DD` flag (parity with the UI picker).
- [x] `verify`: add screen-log integrity check (parseable JSONL,
      required keys present per line).
- [x] Preset ideas parking lot: **weekly squeeze** — reinterpreted as
      combining the *existing* weekly-trend + daily-`bb_squeeze`
      conditions (same pattern as the `weekly_up_daily_dip` preset)
      rather than adding Bollinger Bands to the weekly panel, which
      would have been a bigger change than a one-commit backlog item.
      **Gap-up follow-through** — added a new `gap` DSL condition
      (direction, min_gap_pct, lookback) + parser vocabulary + 1 golden
      fixture + preset (`gap_up_followthrough`: gap up + volume spike +
      uptrend). **Post-earnings drift** — struck, not implemented: it
      needs earnings-announcement dates, which is events/fundamentals
      data explicitly out of scope per TECHNICAL_DESIGN.md §1 ("no
      fundamentals, no intraday, no derivatives data... refuse anything
      outside this scope rather than approximate it"). Revisit only if
      that scope decision itself is revisited.

## 5. UI depth (v0.7 track) — done 2026-07-06

Ordered by daily-use value, not effort.

- [x] **Screen diff ("what changed since last run")** — `dsl.spec_hash()`
      (built on the same `canonicalize_conditions` the golden harness
      now shares, rather than duplicating it) hashes logic+conditions
      with as_of excluded; `/api/screen` looks up the last log entry
      with a matching hash and diffs matched-symbol sets, re-explaining
      each dropped symbol against current data. Badge: NEW tags on
      cards, collapsed "dropped since last run" list with the exact
      failing condition. 4 dedicated tests incl. hash stability under
      key order/default fill and as_of-independence.
- [x] **Full chart modal** — `_referenced_fields`/`_evidence_levels`
      factored out of the spark builder; `POST /api/chart` returns 250
      bars OHLCV lazily per symbol (not embedded in every match, to
      keep the main payload small). Hand-rolled SVG candlesticks +
      volume subpane + drag-to-zoom, zero external libs. Driven live via
      Playwright: candles, EMA overlay, volume, and zoom all confirmed
      rendering correctly against the real 500-symbol store.
- [x] **Watchlist with signal-decay tracking** — `data/watchlist.jsonl`
      (symbol, tagged date, close at tag, the full spec). `GET
      /api/watchlist` re-evaluates the tagged spec against *today's*
      data every time: current close, % move since tag, `still_holds`.
      Acceptance test passed as specified: tag BRKDWN before its
      engineered breakdown (`still_holds=True`), confirm it reads
      `still_holds=False` after — genuine signal-decay detection, not
      just a stored bookmark.
- [x] **Saved custom screens** — `data/user_presets.json`; validated via
      `dsl.validate()` at save time, same as built-ins. Frontend merges
      saved screens into the same `PRESETS` array the dropdown already
      renders (id prefixed `user:`), so the existing selection code
      needed zero changes. Rename/delete via a "manage my screens" panel.
- [x] **Multi-screen dashboard** — `/api/screen` refactored into a
      reusable `_run_screen(spec)` so `POST /api/screen_batch` could run
      N presets (built-in or saved) without duplicating the
      matching/diffing/logging logic. Grid: screen × (matched, top-3,
      new-since-last-run). Live-verified with 3 real presets in one call.
- [x] **Results table ergonomics** — client-side sort (return/RSI/
      price/symbol, asc or desc) and sector filter chips built from the
      current result set, applied without a server round-trip; sticky
      "Matches (N)…" header while scrolling. Near-misses intentionally
      left unsorted/unfiltered (secondary, usually shorter list).

All six driven live against the real server with a temporary
Playwright harness (screenshots + console-error checks), not just
unit-tested — same discipline as v0.6.2. 22 new tests, 137 total.

## 6. Robustness hardening (v0.7 track) — done 2026-07-05

- [x] **P0 — stale-server fix**: `_load_state()` now records the
      store's mtime and rebuilds (under the existing lock, clearing the
      cross-section cache too) whenever it changes — no more silently
      screening yesterday's data after a nightly `update`. Acceptance
      test passes: a monkeypatched store swap mid-session changes
      `as_of` without a restart.
- [x] **Data-quality badges on matches** — `flags: []` per match
      (`jump`, `thin_history`, `stale`), UI shows a small ⚠ with reason
      in a tooltip. Three new demo symbols (JUMPY/THINHIST/STALECO)
      exercise each flag; also live-verified against the real store,
      where it correctly flagged a genuine recently-listed Nifty 500
      name (CPPLUS) as `thin_history`.
- [x] **User config overrides** — `data/config_local.toml` overrides an
      allowlist (liquidity gate, staleness window, the 4 SR
      pivot/clustering constants — moved from `sr.py` into `config.py`
      so overrides actually take effect, `sr.py` keeps aliases for
      compatibility — spark bars, match cap). Unknown keys flagged and
      ignored. `config.config_hash()` logged with every screen-log entry
      and shown in the methodology footer.
- [x] **Parser resilience** — one retry on malformed JSON before giving
      up; failures (post-retry invalid JSON, or DSL validation failure)
      logged to `data/parse_failures.jsonl` — legitimate scope refusals
      are deliberately excluded. `parser.parse_with_assumptions()`
      returns the LLM's optional "assumptions" list; `/api/parse`
      surfaces it, UI renders "interpreted with defaults: …".
      `parser.parse()` stays a backward-compatible thin wrapper.
- [x] **`/api/health`** — mode, as-of, store mtime, panel count,
      benchmark presence, log writability, `git describe --dirty`,
      config hash. Live-curled and confirmed correct.
- [x] **Screen-log rotation** — past 5,000 lines, oldest entries move to
      `data/screen_log.rotated.jsonl`; `verify.check_screen_log` checks
      both files' JSONL integrity together.
- [x] **Golden harness in CI (manual)** — `.github/workflows/
      golden-harness.yml`, `workflow_dispatch` only, needs an
      `ANTHROPIC_API_KEY` repo secret.

All new UI surfaces (data-quality badge, config-hash footer,
assumptions display) driven live against the real server with a
temporary Playwright harness, not just unit-tested — same discipline as
Item 4. 23 new tests, 115 total.

## 9. Evidence-based strategy presets (v0.9) — literature-grounded filters — done 2026-07-06

Goal: every strategy preset traceable to named evidence, with honest
caveats. Deliverable order matters: the literature doc comes FIRST and the
presets implement it — not the reverse.

- [x] **LITERATURE.md** — the review document. One section per strategy
      family; for each: the canonical papers (full citations), the core
      finding, magnitude/robustness, India-specific evidence where it
      exists, known decay/cost caveats, and the exact DSL mapping chosen.
      The vetted family list (implement THESE, do not improvise new ones):
      1. *Cross-sectional momentum* — Jegadeesh & Titman (1993, JF);
         12-1 convention (skip the most recent month — short-term
         reversal, Jegadeesh 1990); Indian confirmation: Sehgal &
         Balakrishnan (2002), and NSE's own NIFTY200 Momentum 30 index
         methodology as practitioner corroboration. Caveat: momentum
         crashes (Daniel & Moskowitz 2016).
      2. *52-week-high anchoring* — George & Hwang (2004, JF): proximity
         to the 52w high predicts returns, distinct from momentum.
      3. *Time-series trend* — Moskowitz, Ooi & Pedersen (2012, JFE);
         Faber (2007) 10-month SMA rule ≈ 200 DMA regime filter.
      4. *MA rules* — Brock, Lakonishok & LeBaron (1992, JF); Han, Yang
         & Zhou (2013): MA timing strongest in high-volatility stocks.
         Honest caveat: BLL profits attenuated after costs in later
         samples (Sullivan, Timmermann & White 1999 data-snooping
         critique) — annotate, don't hide.
      5. *Volume-confirmed momentum* — Lee & Swaminathan (2000, JF):
         momentum interacts with turnover.
      6. *Low-volatility* — Blitz & van Vliet (2007), Ang et al (2006):
         low-vol stocks earn superior risk-adjusted returns; the
         defensive bucket.
      7. *Practitioner trend template* — Minervini/O'Neil stage-2
         criteria; label explicitly as practitioner (weak academic
         support, strong survivor-bias risk in its folklore).
      8. *Consolidation breakouts* — existing flat_base; academic
         evidence weak → labelled "practitioner, unvalidated".
- [x] **Indicator engine additions** — `roc_126`, `roc_252`, `mom_12_1`
      (close.shift(21)/close.shift(252) − 1, i.e. return t−252 → t−21),
      `sma_150` + a slope field for every SMA period (needed for
      "sma_200 rising"), cross-sectional `atr_pct` percentile added to
      the pre-pass alongside RS percentile (ranked ascending: 0 = least
      volatile). `rs_percentile` gained an optional `basis`
      ("return"|"mom_12_1") rather than adding a separate condition type.
- [x] **Preset schema extension** — each preset gains an `evidence`
      object: {basis: "academic"|"practitioner"|"mixed", sources: […],
      finding: str, caveat: str}. UI dropdown shows basis as a small
      color-coded tag; the description panel shows finding + caveat +
      sources BEFORE the user runs it (live-verified via Playwright
      against both an "academic" and a "practitioner" preset). All 19
      pre-existing presets annotated retroactively — several honestly
      say "no dedicated academic study reviewed" rather than a
      manufactured citation. 26 presets total.
- [x] **New strategy presets (7)** — momentum_12_1_leaders, near_52w_
      high_ghw, tsmom_regime, ma_timing_highvol, volume_momentum,
      lowvol_defensive, minervini_stage2, exactly as specced above. Each
      run against the live 500-symbol store (match counts 36-202,
      none 0 or 500) in addition to the engineered synthetic tests below.
- [x] **Golden fixtures + parser vocab** — 4 new fixtures ("12-1
      momentum leaders", "low volatility stocks", "volatile stocks in an
      uptrend", "stage 2 setups" — the full 7-condition conjunction).
      19 → 23 fixtures.
- [x] **Tests** — 20 new: `mom_12_1`'s skip-month construction verified
      against hand-computed values and proven to rank differently from a
      raw-return basis on an engineered spike-in-the-excluded-month case;
      a 4-symbol volatility-dispersion universe (identical drift, only
      `band` intraday-range differs) cleanly separates `atr_pct_
      percentile` into quartiles; each of the 7 new presets checked
      against an engineered match + an engineered rejection case; every
      preset's evidence object schema-checked. 137 → 157 tests. Docs:
      TECHNICAL_DESIGN.md §5/§6a/new §12c + changelog; README test/preset
      counts and vocab table.

## 10. Portfolio allocation engine (v0.10) — done 2026-07-06

Turns a result set + capital + risk tolerance into integer-share position
sizes. It is a *sizing calculator with documented methodology*, not a
recommendation engine — that framing appears in the UI, the docs, and the
API response.

**Methodology (decided now, implement as specced):**
- [x] **Core: fixed-fractional risk sizing** (Van Tharp / Turtle-style):
      per-position risk = capital × risk_per_trade_pct (UI risk presets:
      conservative 0.5% / moderate 1% / aggressive 2%); stop distance =
      2×ATR(14) below entry (consistent with the momentum system's hybrid
      stop); shares = floor(risk ÷ stop_distance); position value capped
      at max_position_pct (default 15%) of capital.
- [x] **Alternative mode: inverse-volatility weights** (naive risk
      parity) over the selected names, same caps.
- [x] **Always-shown baseline: equal weight** — DeMiguel, Garlappi &
      Uppal (2009): 1/N is the honest benchmark no optimiser reliably
      beats out-of-sample on estimated inputs. Returned as a `baseline`
      key alongside risk/inverse_vol results (omitted when the caller
      already requested equal, to avoid a redundant duplicate).
- [x] **Constraints**: max_positions (default 10, caller-ranked — the UI
      uses the current results sort), sector cap (default ≤30% of
      capital per industry), integer shares, min ticket ₹5k (skip
      smaller), explicit cash residual line, **plus an aggregate
      capital cap** — not in the original spec, added after live testing
      found individually-compliant positions summing past 100% of
      capital (see below).
- [x] **Explicit non-goals, documented with reasons in the design doc**:
      NO mean-variance optimisation (estimation error dominates on
      screened subsets — DeMiguel et al), NO Kelly (drawdown profile
      unsuitable for discretionary use), NO return forecasts, NO
      auto-execution. Refusing these is a feature.
- [x] **`screener/allocate.py`** — pure function: (ranked symbols, panels,
      universe, capital, params) → allocation table (symbol, sector,
      entry, shares, value ₹, % of capital, stop level, risk ₹,
      rationale) + summary (deployed, cash, portfolio risk if all stops
      hit, largest sector, n_positions) + excluded-with-reasons list.
      NaN-ATR names excluded with a stated reason, never sized blind.
- [x] **Evidence-trail parity** — per-position sizing rationale string
      ("risk ₹1,000 ÷ stop distance ₹59.65 = 13 shares = ₹14,424
      (14.4%)") in the same ledger style as screen evidence.
- [x] **API + UI** — `POST /api/allocate`; results page gained a
      "💰 allocate" panel (capital input, risk preset, method toggle,
      constraint fields) → position table + equal-weight baseline table
      + CSV export; logged to a new `data/allocation_log.jsonl` (spec
      hash if the originating screen was passed + every sizing param +
      the table) — a sibling to screen_log.jsonl, kept separate since
      the schemas genuinely differ. Live-verified via Playwright against
      the real 500-symbol store (risk method, equal method, custom risk
      preset toggle, CSV export, panel reset on re-run) — this is what
      caught the aggregate-capital-cap bug below; screenshots clean, zero
      console errors.
- [x] **Bug found via live testing, fixed before shipping**: `risk`
      sizes each position independently off the risk budget with no
      built-in awareness of the running total deployed — nine
      individually-15%-capped, distinct-sector positions summed to
      ₹104,193 against a ₹100,000 input in a real screen. Fixed by
      tracking `capital_deployed` the same way `sector_deployed` already
      was; a dedicated regression test (`TestAggregateCapitalCap`)
      reproduces it with 9 synthetic same-drift/distinct-sector symbols
      — the original 4-symbol tests hadn't summed past capital by
      chance, which is why it shipped past unit tests first.
- [x] **Tests (21)** — invariants: Σvalue ≤ capital (incl. the regression
      case above); per-position risk ≤ specified (integer rounding only
      downward); max-position-pct and sector cap enforced; 0-match,
      all-missing-panel, NaN-ATR, tiny-capital degenerate cases; equal
      weight vs risk-sized divergence and inverse-vol favoring calmer
      names on engineered vol dispersion; baseline presence/absence;
      stop-level/risk consistency. 182 tests total.
- [x] **Disclaimer discipline** — allocation responses carry the
      not-investment-advice note (`result["disclaimer"]`); README states
      the scope plainly.

## 11. UI professional redesign (v0.11) — shipped in part 2026-07-06

Keep the audit-desk identity (ink navy, amber, evidence ledgers) — this is
a refinement, not a reskin. Elevate craft, don't chase trends.

- [x] **Split the monolith** — index.html (~960 lines) → served static
      web/app.css, web/app.js, index.html (~85 lines); three new
      `@app.get` routes, no build step, no framework. Verified
      byte-for-byte non-regressive: before/after screenshots pixel-
      identical.
- [x] **Design tokens pass** — every spacing/font-size/radius/state
      value named and documented at the top of app.css. Deliberately
      value-preserving rather than lossily consolidating: the existing
      non-4px spacing values and the ~9-size sans scale were kept as
      named tokens (not force-rounded to "3 mono + 2 sans") since they
      carry real, load-bearing hierarchy across 10+ surfaces —
      collapsing them would have been an unreviewed visual regression
      disguised as a refactor. Mono scale gained one size (12.5/14/
      16/17px) for the match symbol. Rendered output confirmed
      pixel-identical to pre-tokens via screenshot comparison.
- [x] **Layout architecture** (persistent sidebar + main canvas) — done
      2026-08-28 (Item 22 §D), scoped down from the full risk originally
      weighed here: a minimal nav strip mapping existing buttons, not a
      touches-every-panel redesign. Full detail in §D above.
- [x] **Component polish** (partial, by the same reasoning as above —
      toasts were the highest-value, lowest-risk piece; skeleton
      loaders/iconography/card-hierarchy passes deferred alongside the
      layout work since they're most naturally done together with it):
      a single reused toast (`role="status"`, `aria-live="polite"`) for
      previously-silent actions — watchlist add/remove, save/rename/
      delete a custom screen, CSV export.
- [x] **Accessibility floor** — match cards, recent-run rows, and sector
      chips gained `tabindex`/ARIA roles/keyboard activation (a shared
      `onCardKey()` handler); chart modal gained `role="dialog"`, focus
      moved to its close button on open and restored to the trigger on
      close, Escape-to-close; contrast computed via the WCAG
      relative-luminance formula for every token pair — all already
      clear 4.5:1, no color changes needed. define→run→expand→allocate
      verified fully keyboard-operable via a Playwright script driving
      Tab/Enter/Escape.
- [x] **Report/print mode** — `@media print` redefines the token
      palette's colors for a light ink-on-paper scheme (every component
      already drawing from the tokens adapts for free); interactive
      chrome hidden, match evidence forced open, the allocate panel's
      *results* stay visible (only its input controls hide) so a sized
      allocation prints too, not just the screen. Triggered by a
      "🖨 print report" button. Live-verified: results/controls
      correctly shown/hidden under `page.emulateMedia({media:'print'})`.
- [x] **Visual regression baseline** — `web/visual/` (`@playwright/
      test`, its own package.json, not wired into CI — needs a live
      server, same reason as the golden harness): 6 committed baseline
      screenshots (define, results, modal, dashboard, allocate,
      watchlist). A new `SCREENER_FORCE_DEMO=1` env var
      (`webapp._demo_forced()`) boots demo mode for deterministic
      baselines regardless of a local real store. Verified idempotent
      across repeated runs.

## 14. Screen backtester (v0.12) — event-study engine — done 2026-07-06

**The question it answers**: for any DSL spec, what happened after this
signal fired historically — versus just holding the universe? It is an
*edge detector for filters*, NOT a portfolio simulator: no position
sizing, no compounding, no stops, no execution modelling. (That is the
separate momentum backtester's job; this tool decides which signals
deserve that treatment.)

### Methodology — decided now, implement as specced

- [x] **Event definition** — signal(sym, t) = spec evaluates True at bar
      t. Entry event = signal True at t AND no event for that symbol in
      the prior `cooldown` bars (default 20, configurable). Cooldown
      de-duplicates the "signal stays true for 8 consecutive days"
      problem; without it, event counts inflate and return samples are
      near-duplicates.
- [x] **Entry price convention** — entry at the **open of t+1** (signal
      is computed on bar-t close; assuming close-t entry is look-ahead).
      Forward return at horizon h = close[t+h] / open[t+1] − 1, horizons
      h ∈ {5, 20, 60} by default (caller-configurable). Events within h
      bars of the panel's end are excluded from that horizon only
      (never NaN-polluted into stats — and never a raw JSON `nan`
      either, see the bug note below).
- [x] **Baseline (the part most home-built backtests get wrong)** — for
      each event date, the equal-weight mean forward return over the
      SAME horizon of ALL liquidity-passing universe symbols on that
      date. Excess = event return − same-date baseline. Same-date
      universe baseline is primary (controls for market regime at
      signal time); a separate vs-Nifty comparison was scoped out as
      redundant with this — hand-verified in tests with a 3-symbol
      closed-form universe (`TestBaseline`).
- [x] **Costs** — round-trip haircut applied to net figures (default
      0.30% for NSE cash delivery incl. STT/impact at retail size;
      configurable). Gross AND net always shown side by side.
- [x] **Statistics honesty** — report per-horizon: event count, mean,
      median, hit rate (>0 excess), p5/p95, worst-5%-mean. Overlapping
      same-date events across symbols are cross-correlated → also report
      the **event-date portfolio** series (equal-weight excess per
      signal date) and base any dispersion/CI claims on date-level
      block bootstrap (1k resamples, seeded — reproducible), never
      pooled-event t-stats. If event count at a horizon < 30, print
      "insufficient events" instead of stats.
- [x] **Pre-registered hypothesis field** — the run takes an optional
      free-text `hypothesis` ("I expect +1-2% 20-bar excess, hit rate
      ~55%") logged with the result (API response + `backtest_log.jsonl`
      + CLI `--hypothesis`). UI nudges but doesn't force.
- [x] **Sensitivity grid** — perturb the spec's numeric parameters
      (auto-detected: tolerance_pct, min_ratio, value/value_pct,
      max_range_pct, buffer_pct, min_gap_pct, percentile, and generic
      range.min/max — covers rsi/adx bounds and percentile cutoffs) over
      ±2 steps each, one parameter at a time (no full cartesian). Grid
      cells: event count + 20-bar mean excess (net). Verdict: "robust
      across range" if all four variants keep the base run's sign and
      stay ≥25% of its magnitude, else "edge concentrated at one value —
      treat as curve-fit". Costs roughly (1 + 4×n_params)× the core
      runtime since it fully reruns the signal path per variant —
      documented in TECHNICAL_DESIGN.md, exposed as a UI/API/CLI toggle
      so it isn't forced on for slow specs.
- [x] **Survivorship caveat** — current-constituent universe flatters
      dip-buying setups (the ones that died aren't here). Printed on
      EVERY report, API response, CLI report, and CSV-adjacent UI
      panel — not a docs footnote. Numbers are for *ranking filters
      against each other*, not for absolute return expectations.

### Engineering

- [x] **`screener/backtest.py`** — pure functions: (panels, universe,
      spec, params) → events + results dict. No I/O in the core
      (logging lives in webapp.py, same pattern as allocate.py).
- [x] **Vectorized signal path** — per-condition vectorizers producing
      boolean Series over the whole panel (compare/range/trend/change/
      cross/proximity/support_at_ma/volume_spike/gap/tight_range/
      flat_base/candle/rel_strength/sector/weekly-timeframe vectorize
      exactly; the expensive set — near_support, near_resistance,
      breakout_resistance, bb_squeeze, rs_percentile, sector_rank,
      atr_pct_percentile — computes on a `stride`-bar date grid,
      forward-filled between samples, approximation documented).
      **CRITICAL acceptance test implemented**
      (`verify_vectorizer_consistency`): exact match against
      `evaluate_symbol()` at every sampled date for cheap-only specs;
      at stride-grid dates only for specs touching an expensive type
      (that's the actual guarantee the stride approximation makes, so
      that's what's tested — see TECHNICAL_DESIGN.md).
- [x] **Cross-sectional history** — done via a **simpler path than
      specced**: rather than a new vectorized date-indexed rank
      rebuild in cross_section.py, the existing single-date
      `build_cross_section()` is called once per stride-grid date (not
      once per bar) and results are forward-filled the same way as the
      expensive per-symbol types. Measured fast enough in practice
      (~30-40s for 500 symbols/5y at one window) that the heavier
      vectorized-matrix rewrite wasn't needed — revisit only if a
      future spec needs multiple distinct windows at once and this
      path becomes the bottleneck.
- [x] **Perf gate** — measured live against the real 500-symbol/5y
      store, no sensitivity grid: a cheap-conditions-only spec ~13-19s
      (well under the 60s target); near_support ~91s, bb_squeeze ~34s,
      rs_percentile ~37s (all under the 3min target) — **at
      `stride=20`, not the originally-planned `stride=5`**. stride=5
      measured at ~6-15 minutes for the expensive types — infeasible —
      so the shipped default was raised and documented honestly rather
      than claiming a number that didn't hold up under measurement.
      The sensitivity grid multiplies this by roughly (1 + 4×n_params)
      since it reruns the full signal path per variant; see the
      Methodology section above.
- [x] **API + UI** — `POST /api/backtest` (spec + params + hypothesis) →
      results; UI "🧪 backtest" panel: summary table per horizon
      (gross/net vs. same-date baseline, hit rate, p5/p95, worst-5%),
      excess-return histogram vs. baseline, event-timeline bar chart
      (events per month), sensitivity table with the verdict line,
      survivorship banner, CSV export of the per-event table. Runs
      logged (spec hash + params + hypothesis + per-horizon summary) to
      a new `data/backtest_log.jsonl`, sibling to screen/allocation
      logs. Live-verified via Playwright against the real store: zero
      console errors, correct rendering (cheap spec, sensitivity grid
      on and off), print-mode results visibility.
- [x] **CLI** — `backtest "<query>" [--preset id] [--json] [--horizons
      ...] [--cooldown N] [--cost-pct X] [--stride N] [--min-events N]
      [--hypothesis "..."] [--no-sensitivity]` with a readable text
      report; verified against the real 500-symbol store.
- [ ] **Preset evidence loop-closure** — explicitly deferred, not
      struck: adding each of the 26 presets' own backtest summary to
      its evidence object is a distinct, sizeable follow-up (running
      and curating 26 backtests, deciding a consistent robust/fragile
      wording) rather than a natural extension of shipping the engine
      itself. Revisit as its own scoped effort.

### Tests (27 new — ≥15 target exceeded)

- [x] Engineered edge: universe where signal (volume spike) precedes a
      +5% drift → positive excess found; same construction with the
      trigger shuffled onto unrelated dates → excess ≈ 0 (the null
      works). `TestEngineeredEdgeAndNull`.
- [x] Dedup: 8-consecutive-day signal → exactly 1 event; signal
      recurring after cooldown → 2 events; recurrence *within* cooldown
      → still 1 event. `TestDedupEvents`.
- [x] Entry convention: hand-computed forward return from open[t+1]
      matches; event at panel-end excluded from long horizons only, not
      dropped outright. `TestEntryConvention`.
- [x] Baseline: 3-symbol universe, hand-computed same-date baseline
      (closed-form constant-drift series). `TestBaseline`.
- [x] Vectorizer≡evaluator consistency — cheap-only, expensive-symbol,
      expensive-cross-sectional, and weekly-timeframe specs, each
      against the real evaluator function. `TestVectorizerConsistency`.
- [x] Cost arithmetic: net = gross − round-trip on both sides.
      `TestCosts`.
- [x] <30 events → stats suppressed; bootstrap reproducible via seed
      (same seed ⇒ identical CI, different seed ⇒ different CI).
      `TestInsufficientEvents`, `TestBootstrapDeterminism`.
- [x] Liquidity filtering excludes an illiquid symbol from both events
      and the baseline pool. `TestLiquidityFiltering`.
- [x] Sensitivity grid structure/verdict; hypothesis/survivorship
      metadata always present; event-timeline counts sum to the total.
      `TestSensitivityGrid`, `TestMetadata`, `TestEventTimeline`.
- [x] **Bug found via live testing, fixed before shipping (JSON)**: the
      first real `/api/backtest` call 500'd — `json.dumps` rejects a
      raw Python `nan`, which a horizon-truncated event's row legitimately
      contains. Fixed with an explicit NaN→`None` pass over the events
      table before it leaves `backtest_spec`; regression test
      `TestJSONSerialization` round-trips a truncated-event result
      through `json.dumps`.
- [x] **Bug found via live testing, fixed before shipping (perf)**:
      `near_support`/`breakout_resistance`/`bb_squeeze` at the
      originally-planned `stride=5` took 6-15 minutes for a single
      condition over the real store — see the Perf gate bullet above.
      `stride=20` became the shipped default after live measurement.
- [x] **Pre-existing bug found via this item's own test suite, fixed**:
      `cross_section.py`'s in-process cache keys on `id(panels)` alone
      (a risk its own docstring already flagged). This item's tests
      build and discard many short-lived synthetic `panels` dicts,
      which started intermittently corrupting unrelated preset tests
      elsewhere in the same pytest run via CPython id-reuse after
      garbage collection. Fixed by adding `frozenset(panels)` (the
      symbol set) to the cache key; regression test
      `test_cache_key_not_fooled_by_id_reuse` plants a stale entry
      under the real id() with a different symbol set and confirms the
      genuine computation wins.
- [x] 4 webapp-level `/api/backtest` contract tests (200 shape, 422 on
      an empty spec, 422 on empty horizons, log-file write). Tests:
      185 → 212 (22 in `tests/test_backtest.py` including the JSON
      regression test above, 4 in `TestBacktestEndpoint`, 1
      cross-section cache-safety regression test).

## 15. Equity depth track (v0.13) — universe expansion within equities

~~Multi-asset expansion (FX Phase B, crypto Phase C)~~ — **descoped
2026-07-07**: equity only for now; other asset classes get separate
engines later rather than field-mask/calendar abstractions here. This
removes the field-mask, calendar, and bars_per_year workstreams entirely;
the freed budget goes to equity depth. Cross-universe screens remain
deferred. US equities / MCX / F&O deferrals stand as recorded.

### A. Equity universe registry (registry-lite) — done 2026-07-10

All universes share NSE calendar, INR, and the full field set — so the
registry holds only: {id, name, benchmark, liquidity_gate,
survivorship_note}. No asset-class branching anywhere. Landed in three
slices, all 2026-07-10 except the first: a foundation refactor
(2026-07-09, zero behaviour change, `nifty500` only), onboarding a real
second universe (`nse_full`) once the foundation was proven, and a
same-day follow-ups batch (`nse_etf`, the sector-data-gap warning,
preset `universes` tags) once the sequencing note flagged it as
unblocked and actionable.

- [x] `screener/universes.py` — registry with **three** universes:
      `nifty500` (existing), `nse_full` (all NSE EQ-series symbols,
      2,047 per NSE's own equity listing — vs. nifty500's ~500), and
      `nse_etf` (36 curated broad domestic equity-index ETFs — see the
      dedicated bullet below). `liquidity_gate_cr` is the first field
      that earned its place on `Universe`: nse_full's much longer tail
      of thin names needs a stricter ₹2cr floor vs. nifty500's ₹0.5cr,
      and nse_etf needs a looser ₹0.1cr floor (ETF unit turnover runs
      lower even for large, legitimate funds). `sector_enabled` is
      still not a field — NSE's raw listing carries no sector/industry
      classification (an index-methodology concept, not a raw-listing
      one), so `sector`/`sector_rank` conditions simply find nothing to
      match for nse_full/nse_etf; the existing NaN-industry handling
      already degrades gracefully (now paired with the sector-data-gap
      warning below so this isn't a silent zero-match), no registry
      flag needed.
- [x] Per-universe storage `data/{universe_id}/…` (prices.parquet,
      universe.csv, benchmark.parquet). `config.py` gained
      `price_store()`/`universe_file()`/`benchmark_store()` functions
      (default-universe case still resolves through the existing
      `PRICE_STORE`/`UNIVERSE_FILE`/`BENCHMARK_STORE` attributes so
      `monkeypatch.setattr(config, "PRICE_STORE", …)`-style test
      fixtures kept working unchanged), plus `config.liquidity_gate_cr
      (universe_id)` with the same deferral pattern — nifty500 still
      honours a `config_local.toml` override of `MIN_MEDIAN_TURNOVER_CR`,
      nse_full uses its own fixed registry value. An idempotent
      `_migrate_legacy_nifty500_layout()` runs at import time and moved
      the real dev-machine store from flat `data/` into `data/nifty500/`
      on first run — verified against the actual 500-symbol store, not
      just synthetic data. Screen-log entries gain a `universe` field;
      old entries without it default to `nifty500` on read
      (`GET /api/log`), not backfilled in place.
- [x] `--universe` on `backfill`/`update`/`verify`/`screen`/`backtest`
      (argparse `choices` gives free validation + a helpful error) —
      `python -m screener.cli backfill --universe nse_full` ran the real
      2,047-symbol backfill (2,065,698 rows, 2021-07-12 → 2026-07-10, via
      the existing yfinance pipeline — no new adjustment-correctness
      code, just a bigger symbol list; took ~15 minutes live, well under
      the originally-estimated 30-60 given yfinance's chunked download
      held up fine at this scale).
- [x] **Webapp universe selector** — `GET /api/universes` (registered
      universes + which is active), `POST /api/universe` (switches a
      single process-wide active universe — this is a local, single-user
      tool, not multi-tenant, so a per-request universe field on every
      endpoint would be unused generality; every existing endpoint
      already reads through `_load_state(_ACTIVE_UNIVERSE)`). A header
      `<select>` in the UI, hidden when fewer than 2 universes are
      registered. Switching resets any in-progress screen/allocation/
      backtest (a prior universe's results no longer apply). First load
      of a not-yet-cached universe in a server session is a real,
      honestly-messaged cost (nse_full: ~165s to build 1,956 panels
      cold) — cached per-universe after that, confirmed instant on
      repeat switches via live testing.
- [x] **Memory gate (hard) — PASSES, no architecture change needed**:
      measured live with both universes' panels resident simultaneously
      (500 nifty500 + 1,956 nse_full, 91 nse_full symbols dropped by the
      existing 60-bar-minimum filter) — peak RSS 782 MB, comfortably
      under the 4 GB target. The on-demand LRU panel-build fallback the
      spec allowed for was not needed.
- [x] **Bug found via live testing, fixed before shipping**: the
      backtest survivorship caveat was hardcoded to `backtest.py`'s own
      nifty500-worded constant regardless of which universe was actually
      active — an nse_full backtest printed a caveat claiming "Nifty 500
      constituent list," which is simply wrong for a 2,047-symbol
      universe with even heavier churn. Fixed by threading
      `universes.get(universe_id).survivorship_note` through
      `backtest_spec()`'s new `survivorship_note` parameter (CLI and
      webapp both pass it; the module constant remains the default for
      any caller that doesn't), with a regression test asserting the
      webapp backtest endpoint's caveat text matches the active universe.
- [x] **Zero nifty500 behaviour change, verified**: full suite green
      (252 tests — 225 after the foundation slice, 11 for nse_full/the
      selector/the survivorship fix, 16 more for the follow-ups batch),
      and live-checked against the real 500-symbol store —
      `screen`/`backtest` CLI commands and the webapp both produce
      identical results after migration as before it (same match
      counts, same `as_of`, `panel_count: 500`).
- [x] **Sector-data gap warning (from v0.13.0 review) — done 2026-07-10**:
      `evaluator.sector_data_gap_warning(screen, universe)` — `None` if
      the spec doesn't use `sector`/`sector_rank`, or the universe has
      any non-null `industry` value; otherwise a warning string. Wired
      into `/api/screen` and `/api/backtest` responses (a `warnings`
      list, rendered as a banner in the UI) and both CLI commands
      (printed before the run). Live-verified: a `sector_rank` screen
      against the real `nse_full` store now prints the warning and an
      honest "0 matches," instead of a silent, confusing zero.
- [x] **`nse_etf` onboarded — done 2026-07-10**: a *curated* list of 36
      broad domestic equity-index ETFs (NIFTYBEES, BANKBEES, NIF100BEES,
      etc.), not an automatic fetch-and-classify — NSE's own ETF listing
      (`eq_etfseclist.csv`) has an `Underlying` column too inconsistent
      to classify reliably by keyword (fund names leak into what should
      be index names for a large share of its ~330 rows; checked live
      before deciding this, the same "verify the real data before
      estimating scope" lesson as `nse_full`'s bhavcopy pivot). Each
      curated symbol was cross-checked against a live fetch and tracks a
      well-known broad index; gold/silver/commodity/debt/international-
      index/money-market ETFs excluded per "equity-index ETFs only."
      Real backfill run: 36 symbols, 35,905 rows — under a minute live.
      `liquidity_gate_cr=0.1` (ETF unit turnover runs lower than
      growth-stock turnover even for large, legitimate funds).
- [x] **Preset `universes` tags — done 2026-07-10**: computed from each
      preset's spec (does it use `sector`/`sector_rank`?) at import time
      in `presets.py`, not hand-maintained per preset — a new preset is
      tagged correctly automatically. Today: 2 of 26 presets
      (`sector_leader_pullback`, `lagging_sector_bounce`) are tagged
      `["nifty500"]` only; the rest are tagged for every registered
      universe. `GET /api/presets` exposes the field; the UI preset
      dropdown filters to it and rebuilds on every universe switch —
      live-verified via Playwright (the two sector presets disappear on
      `nse_full`/`nse_etf`, reappear on switching back).
- [ ] **Not built this pass**: the fuller original registry schema
      (`symbol_source` as a stored callable rather than `universe.py`'s
      internal `_FETCHERS` dispatch dict).

### B. Survivorship mitigation — point-in-time index membership

The single biggest robustness upgrade available to the backtester. NSE
publishes semi-annual index reconstitution changes; build a membership
history file (symbol, entry_date, exit_date) for Nifty 500.

- [ ] `data/nifty500/membership.csv` + ingestion helper — sources: NSE
      index press releases / historical constituent archives; accept
      that coverage starts wherever records allow (target: full 5y
      window; document actual coverage achieved).
- [ ] Backtester consumes it: a symbol is eligible for events only
      between entry_date and exit_date — kills the "2025 IPO appears in
      2022 screens" inclusion bias.
- [ ] **Honest limitation, stated in the survivorship note**: delisted/
      dropped names whose PRICE DATA we lack still can't contribute
      losing events — membership dates fix inclusion bias, not data
      absence. The note quantifies it: "N symbols entered/exited the
      index in the window; price history exists for M of them."
- [ ] Screener (as-of replay) gets the same eligibility filter behind a
      flag (default on for backtests, on for historical as-of screens,
      irrelevant for latest).

### C. Equity-native conditions (post-bhavcopy-cutover + breadth)

- [ ] Bhavcopy cutover completes per Item 2 (clock: started 2026-07-05,
      eligible ~2026-07-19) — prerequisite for nse_full symbol list.
      **No longer a prerequisite for delivery data** (see below —
      that turned out separable).
- [x] `delivery` DSL condition + vocabulary + accumulation preset
      (volume spike + delivery ≥ 60%) — **done 2026-08-28, decoupled
      from the cutover** (Item 22; full detail in Item 2's own
      checklist above and TECHNICAL_DESIGN.md §4a) — did NOT wait for
      this item's own bhavcopy-cutover prerequisite line above.
- [x] **Market breadth regime fields** — DONE 2026-07-12, buildable
      independently of the bhavcopy cutover (confirmed: uses the
      existing per-symbol SMA200/high series already computed for every
      registered universe, no bhavcopy/delivery data needed). Computed
      from the universe itself into the cross-sectional pre-pass:
      `pct_above_200dma`, `pct_at_20d_high`; new `breadth` condition
      ("market breadth positive" → pct_above_200dma ≥ 50), wired through
      screening, evidence, and the backtester's vectorized path
      (`compute_breadth_series`/`_vec_breadth`, verified exact against
      the row-by-row evaluator — not stride-approximated). Regime
      context for every equity screen without external data. Golden
      fixture + LITERATURE.md §9 annotation (practitioner basis, regime
      qualifier, weak alone — no fabricated citation for the exact
      two-field construction). 11 new tests.
- [ ] Backtest loop: rerun the strategy-preset evidence closure on
      nse_full vs nifty500 — does the edge strengthen in the broader,
      less-efficient universe (the momentum literature says it should)
      or was it a large-cap artifact? That comparison is the payoff of
      this whole item. **Blocked on Rohit's pre-registered hypotheses**
      per preset per universe (the whole point of pre-registering is
      writing the prediction down before running the analysis) —
      deliberately not run yet; breadth fields above were scoped and
      shipped separately so this gate doesn't block the tooling.

## 16. Cohort tracker (v0.14) — out-of-sample filter validation

Walk-forward complement to the Item-14 backtester: freeze a cohort of
matches at signal time, track forward at the SAME horizons/baseline/
conventions, aggregate per spec into an IS-vs-OOS scorecard. Forward
cohorts are survivorship-free by construction — the one bias the
backtester cannot fully remove. This is a *filter validator*, not a
trade tracker: no fills, no partial exits, no P&L accounting.

### Data model & conventions (decided; implement as specced)

- [x] **Cohort record** (data/{universe}/cohorts.jsonl): {cohort_id,
      created_ts, universe, spec (full) + spec_hash, symbols[], weights
      (equal | allocation payload w/ method+params), entry_date (first
      trading day AFTER creation), status: pending|active|completed,
      notes}. **Dates frozen, never prices** — the store is
      split/bonus-adjusted and adjustment rewrites history; entry price
      is always recomputed as open[entry_date] from the current series.
      A test simulates a retroactive adjustment (halve the series) and
      asserts returns are invariant.
- [x] **Entry convention** — open of entry_date, identical to the
      backtester. Day-0 = pending: no returns displayed, ever, until
      the entry bar exists.
- [x] **Milestone snapshots** — at 5/20/60 bars post-entry, per-symbol
      and cohort-aggregate metrics freeze permanently into the record
      (close[entry+h]/open[entry]−1, gross and net at the universe's
      cost default); a live "current" row keeps drifting for active
      view only. At 60 bars → completed (archived, still in scorecard).
- [x] **Baseline parity** — same-date equal-weight universe forward
      return (liquidity-passing set as of entry_date), computed by the
      SAME code path as the backtester baseline (refactor to a shared
      helper; no reimplementation). Nifty secondary. Excess is the
      headline number everywhere.
- [x] **Symbol lifecycle** — stale/suspended symbol (last bar < store
      latest): flag on the row, carry last available close, cohort
      aggregate notes "N of M symbols stale". Never silently dropped —
      dropping losers is exactly the bias this tool exists to avoid.

### Scorecard (the payoff)

- [x] **Per-spec aggregation** — group cohorts by spec_hash: cohorts n,
      total names, per-horizon mean/median excess (net), hit rate,
      side-by-side with the backtester's IS numbers for the same
      spec_hash (looked up from logged backtest runs). Footnote fixed:
      "IS is survivorship-flattered; OOS is small-sample."
- [x] **Small-N honesty** — < 20 names at a horizon → "insufficient
      sample", no mean printed. No significance claims at any N; this
      is evidence accumulation, not hypothesis testing.
- [x] **Preset evidence loop** — completed-cohort OOS summaries feed
      the same evidence objects the deferred backtest loop-closure
      targets; one mechanism, two sources, clearly labelled IS vs OOS.

### Surfaces

- [x] **UI** — results view: "Track these matches" (implemented as
      track-all, the spec's explicitly named fallback to a per-row
      checkbox subset — the results view has no existing multi-select
      affordance to hang a subset picker off, and every match is
      already a deliberate output of the screen); allocation view:
      "Track this portfolio" (weights derived from position values).
      Cohorts tab: active list (age, current net, next milestone),
      cohort detail (per-symbol table + click-to-chart with an
      entry-date marker line, reusing the existing full-chart modal
      instead of a second small-sparkline renderer), spec scorecard
      view. Survivorship-free note on the scorecard and cohort detail.
- [x] **API** — POST /api/cohorts (create), GET /api/cohorts[?spec_hash],
      GET /api/cohorts/{id}, GET /api/scorecard/{spec_hash}. Cohort
      creation's replay discipline is the cohort record itself
      (permanent, spec+spec_hash+symbols+weights+notes+created_ts,
      never rotated) rather than a duplicate entry in screen_log.jsonl,
      whose entry shape (as_of/stats/matched) doesn't fit a cohort and
      whose 5000-line rotation would eventually drop it.
- [x] **CLI** — `cohort create --from-last-screen [--symbols ...]`,
      `cohort list`, `cohort show <id>`, `scorecard <spec_hash|preset>`.
      Nightly refresh piggybacks `update` (milestones are computed
      lazily from dates, so "refresh" is just viewing — no cron state).

### Tests (≥14)

- [x] Adjustment invariance (the retroactive-halving test above).
- [x] Pending: day-0 cohort shows no returns; entry appears next bar.
- [x] Milestone freeze: metrics at h=5 identical when recomputed later.
- [x] Baseline parity: cohort baseline == backtester baseline on the
      same engineered universe/date (shared-helper equality test).
- [x] Stale symbol flagged and retained in aggregates.
- [x] Scorecard: two engineered cohorts of one spec aggregate
      correctly; IS lookup joins on spec_hash; <20-name suppression.
- [x] Completion at 60 bars; archived cohorts still in scorecard.
- [x] Weights: allocation-weighted cohort return differs correctly
      from equal-weight on engineered dispersion.

## 17. Cohort replay & performance engine (v0.15) — in-sample cohort testing

Create a cohort as of ANY historical date and evaluate it to any later
date up to data availability, with a full performance panel. One metrics
engine serves BOTH modes: replay cohorts get long windows instantly;
forward cohorts get the same panel with end = latest bar. Reuses the
Item-16 record (dates-not-prices, entry at next open, shared baseline
helper) — this is an extension, not a fork.

### Integrity wall (the non-negotiable)

- [x] **`mode: "forward" | "replay"`** on every cohort. Replay = any
      cohort whose as-of date predates its creation timestamp; set
      automatically, never user-editable. Replay cohorts are
      **excluded from the OOS scorecard by default** — the date was
      chosen with the future visible, so they are in-sample by
      construction. Scorecard shows them, if at all, in a separate
      clearly-labelled "replay (in-sample)" grouping. UI badge on every
      replay cohort; survivorship note auto-attached (historical
      constituents problem, same as the backtester; membership filter
      from Item 15-B applies when built). A test asserts a replay
      cohort cannot enter the OOS aggregate.

### Creation

- [x] Natural flow: run a screen with the existing as-of picker →
      "Track these matches" → replay cohort with as_of = the screen's
      date, entry = next trading day's open. API `as_of` param on
      POST /api/cohorts; CLI `cohort create --as-of YYYY-MM-DD`.
      Validation: as_of must exist in the store and leave ≥1 later bar.

### Performance engine (`screener/cohort_perf.py`, pure functions)

- [x] **Window**: open[entry_date] → close[min(end_date, latest bar)];
      `end_date` param on evaluation (API GET /api/cohorts/{id}/
      performance?end=…, CLI `cohort perf <id> [--end]`), default
      latest. end < entry+1 → pending semantics, no metrics.
- [x] **Metric set (locked)** — cohort level, weighted (equal or
      allocation weights): cumulative return gross & net (round-trip
      haircut); excess vs same-entry-date universe baseline over the
      identical window (shared helper — never reimplemented) and vs
      Nifty; annualised volatility of daily cohort returns (√252);
      max drawdown on the cohort equity curve with peak/trough dates;
      hit rates (% names positive, % beating baseline); best/worst
      contributors by weighted contribution. **Sharpe reported only
      when window ≥ 60 bars**, else "window too short" — annualised
      Sharpe on a fortnight is noise and the tool says so.
- [x] **Per-symbol table**: entry px, end px, return g/n, excess,
      own max DD, weight, contribution; stale symbols flagged and
      retained (Item-16 rule unchanged).
- [x] **Equity curve series** (cohort vs baseline vs Nifty, indexed to
      100 at entry) returned for charting; UI cohort-detail view gains
      the curve chart + metrics panel; milestone table (5/20/60)
      retained alongside — milestones remain the cross-cohort
      comparison units, the panel is the deep dive.
- [x] Existing forward cohorts gain the same panel with zero migration
      (mode defaults to "forward" on read for old records).

### Tests (≥12)

- [x] Replay excluded from OOS scorecard (the wall test).
- [x] Mode auto-set; not user-overridable via API payload.
- [x] Hand-computed window return, excess, and max drawdown (incl. DD
      dates) on an engineered path; equity curve indexes to 100.
- [x] end_date clamping to latest bar; end<entry+1 → pending; end on a
      non-trading day resolves to prior bar.
- [x] Sharpe suppressed under 60 bars, present and hand-checked over.
- [x] Weighted vs equal contribution arithmetic on dispersion.
- [x] Adjustment invariance holds for replay windows (reuse the
      halving test at a historical as_of).
- [x] Old cohort records (pre-mode) readable, default forward.

## 18. v1.0 milestone + post-1.0 horizon (planned 2026-07-12)

### The v1.0 gate — "done" for the current arc

Tag v1.0 when ALL of: cutover chain complete (Item 2); the
nifty500-vs-nse_full comparison run executed with pre-registered
hypotheses and preset evidence loop closed (IS numbers in); Item 15-B
membership shipped at whatever coverage the archaeology supports;
v0.11 sidebar landed; and the three v1.0-hardening items below. v1.0
is a statement: the *engine* is finished; what grows after is
evidence, process, and analysis layers on top.

### v1.0 hardening (small, do before the tag)

- [x] **Data backup discipline** (v0.16.1, §12k) — `screener/backup.py`
      snapshots cohorts.jsonl (all universes) + screen/allocation/backtest
      logs + watchlist + saved presets into `data/backups/<ts>/`, rotated
      to 30. Nightly cron documented as `update && verify && backup`; the
      off-machine copy is a documented manual step (rclone/rsync/cloud
      sync), not automated — see README and TECHNICAL_DESIGN §11/§12k. A
      `verify` check confirms the latest backup exists and every file in
      it parses (WARN if missing, FAIL if corrupted). membership.csv does
      not yet exist as a store (Item 15-B is unshipped) — nothing to back
      up there yet; revisit when it lands.
- [x] **Schema versioning** (v0.16.1, §12k) — `SCHEMA_VERSION` +
      `migrate_record()` added to `cohorts.py` (mode/as_of) and to
      `webapp.py`'s screen log and backtest log (`universe` field),
      consolidating scattered inline `.setdefault()` defaulting into one
      migration function per store, applied at every read site that
      consumes the field. `cohorts._load_all()` migrates *and persists*
      the change back to disk (caught in testing: an earlier draft only
      migrated in memory, so old records would have re-migrated forever
      without ever actually landing). `allocation_log.jsonl`/
      `watchlist.jsonl` deliberately left unversioned — neither has ever
      changed shape.
- [x] **Docs completeness pass** (v0.16.1, §12k) — narrower than this
      item assumed: independent re-read found §12h/§12i/§12j (cohorts,
      replay, deletion tiers, breadth) already had substantial dedicated
      prose, not "changelog-only." Added: §12k itself, §11's check-count
      and cron-line refresh, README's nightly-cron/backup-CLI/test-count
      updates. LITERATURE.md's evidence loop-closure numbers correctly
      stay deferred — not actionable until the nifty500-vs-nse_full
      comparison run lands (blocked on pre-registered hypotheses).

### Post-1.0 tracks (directional — full spec written when picked up)

- [ ] **T1. Evidence protocol (process, not code — highest value) —
      DRAFTED 2026-07-21/22, needs Rohit's sign-off, not yet governing
      anything.** `EVIDENCE_PROTOCOL.md` (new) codifies the lifecycle of
      a filter — pre-registration (points at the existing
      `--hypothesis` flag, today a discipline not a code gate);
      retirement rule **[LOCKED]**, decided before results exist: ≥6
      forward cohorts AND ≥90 days → retire if 20-bar OOS mean excess <
      0 OR hit rate < 45% (the 20-bar horizon is this session's own
      judgment call, not specified in this locked text — flagged in the
      doc for sign-off); promotion rule **[PROPOSAL, not built]** —
      mirrors retirement's strictness, deliberately left uncoded
      pending sign-off since this codebase has no execution layer to
      promote a filter *into* anyway; weekly scorecard review ritual
      **[PROPOSAL]**. Small code support shipped: `cohorts.scorecard()`
      gained a `retirement` block (computed automatically, every call,
      diagnostic only — nothing archives a preset automatically, a
      human edits the dict literal by hand per the doc's §2); `presets.py`
      gained `STATUS_ACTIVE`/`STATUS_ARCHIVED`, `active_presets()`
      (excludes archived from discovery, `get()` still resolves any
      preset by id), and import-time validation of a `retirement_record`
      on any archived preset. Surfaced in the CLI `scorecard` command
      and the webapp cohorts→scorecard view. 13 new tests, 408 total,
      green. Live-verified against the real store. See
      TECHNICAL_DESIGN.md §12n. **Promotion rule and the review ritual
      itself still need your read — see EVIDENCE_PROTOCOL.md's
      sign-off checklist at the bottom.**
- [ ] **T2. Regime-conditional backtests.** Breadth fields exist —
      extend the backtester to split every report by regime at signal
      time (breadth positive/negative, optionally trend of Nifty):
      "support-at-50EMA carries +1.4% excess in positive breadth,
      −0.3% in negative" is the analysis layer the regime fields were
      built for. Cheap on existing machinery; sensitivity-grid-style
      output with the same small-N suppression.
- [ ] **T3. Daily signal digest.** Cron-driven: after nightly
      update+verify, diff saved screens (spec-hash machinery exists),
      collect new entrants + cohort milestones reached + breadth
      regime flips, send one Telegram/email digest. Read-only, no
      execution. Prior art exists (funding-arb Telegram alerter).
- [ ] **T4. Order-basket export (bridge, not execution).** From an
      allocation result: broker-importable basket CSV (Zerodha/Upstox
      formats), with the sizing rationale embedded as comments where
      the format allows. Explicitly NOT auto-execution — the tool's
      no-execution line stays.
- [ ] **T5. Cross-screen portfolio lens.** Aggregate view over active
      cohorts/allocations: symbol overlap ("RELIANCE appears in 3 of
      your 5 tracked screens"), combined sector exposure vs caps,
      total capital-if-all-followed. Concentration risk made visible
      before it's taken.
- [ ] **T6 (standing deferrals).** Separate asset-class engines (FX/
      crypto — Rohit's stated later goal), intraday, fundamentals,
      nested boolean logic: unchanged, revisit on concrete need.

Suggested order: hardening → tag v1.0 → T1 (before more evidence
accumulates under undefined rules) → T2 → T3 → T4/T5 by appetite.

## 19. Link (2003) practitioner screens (v0.17) — High Probability Trading — COMPLETE

Source: Marcel Link, *High Probability Trading*, McGraw-Hill 2003 —
reviewed in full 2026-07-13 (chat session; chapter-end rule lists +
Ch. 10 composite). Every preset here is `basis: practitioner`,
`source: Link (2003)` with honest caveats, and earns nothing until it
survives the same backtest + cohort gauntlet as the academic presets.
LITERATURE.md gains a cited section — concepts paraphrased in our own
words, never passages. Shipped whole, including divergence — the
item's own named risk item — with zero vectorizer-consistency
mismatches against the real 500-symbol store. See TECHNICAL_DESIGN.md
§12l, LITERATURE.md §10, changelog v0.17.0.

### Engine additions

- [x] **Stochastics (slow, 14-3-3)** — panel fields `stoch_k`, `stoch_d`:
      raw %K = 100·(close − LL14)/(HH14 − LL14); slow %K = SMA3(raw);
      %D = SMA3(slow %K). HH14=LL14 (zero range) ⇒ NaN, fails closed.
      Hand-checked test against a worked example. `cross` on
      stoch_k/stoch_d works free once the fields exist.
- [x] **`adx_slope`** — 5-bar diff, same pattern as EMA slopes (Link:
      rising ADX = strengthening trend; his thresholds 30/20 vs our
      canonical 25 — presets below use HIS numbers, tagged as such).
- [x] Both fields added to KNOWN_FIELDS, weekly panel excluded (daily
      only, v1), sparkline plottable-set updated for stoch bands? No —
      oscillators don't overlay price; skip.

### New condition types (exact formulas — the DSL contract)

- [x] **`threshold_cross`** —
      {"type":"threshold_cross","field":F,"level":N,
       "direction":"above"|"below","lookback":3}.
      True iff ∃ j in window: field[j−1] ≤ level < field[j] (above;
      mirror below). NaN on either side of a candidate bar ⇒ that bar
      can't cross. Vectorizes trivially (cheap set in the backtester).
- [x] **`persistence`** —
      {"type":"persistence","field":F,"op":OP,"value":N,"bars":M}.
      True iff ALL of the last M bars satisfy field OP value; any NaN
      in the window ⇒ False. Link Ch. 7: an oscillator pinned at an
      extreme for an extended period signals a strong trend, not a
      reversal. Vectorizes trivially.
- [x] **`divergence`** — the fuzziest; ONE strict formula, no options:
      {"type":"divergence","kind":"bullish"|"bearish",
       "oscillator":"rsi"|"stoch_k","lookback":40}.
      Bullish: take the two most recent CONFIRMED price pivot lows
      (fractal k=5, ≥5 bars apart, both inside the lookback window);
      require price: low(P2) < low(P1) strictly, AND oscillator at
      those same two pivot dates: osc(P2) > osc(P1) strictly.
      Bearish is the exact mirror on pivot highs. Fewer than two
      confirmed pivots ⇒ False. Reuses sr.find_pivots — no new pivot
      machinery. Backtester: expensive set (stride grid), consistency-
      gated like near_support. Explainer must show both pivot dates,
      both prices, both oscillator values.

### Presets (5, all practitioner-tagged)

- [x] `link_high_probability_pullback` — the Ch. 10 composite,
      flagship: weekly trend up + daily support_at_ma(ema_50, 1.5, 3)
      + range rsi 35–55 (pulled back, not collapsed, not chasing) +
      range adx min 30 (Link's strong-trend line). Caveat: composite
      of individually-plausible rules; the composite itself is
      untested folklore until our numbers land.
- [x] `link_oscillator_timed_entry` — trend up + threshold_cross rsi
      above 40 (lookback 3) + range adx min 30. Ch. 7's "buy the
      oversold reset in an uptrend, on the turn, never into it".
- [x] `link_trend_breakout` — Ch. 8 refinement of our existing
      breakout preset: tight_range(10, 8) + breakout_resistance(5) +
      volume_spike 1.5 + weekly trend up ("breakouts in the direction
      of the major trend work best").
- [x] `link_persistent_strength` — persistence rsi ≥ 60 for 15 bars +
      trend up. The anti-naive screen: pinned-high RSI as trend
      confirmation, not a sell signal.
- [x] `link_bullish_divergence` — divergence bullish (rsi) +
      near_support 3.0. Reversal screen; tagged lowest-confidence
      (divergence has the weakest evidence basis of the five — say so
      in the evidence object).

- [ ] **Divergence recall follow-up (spec flaw found in 07-17 sync
      review — attribution: the spec, not the implementation).** "Two
      most recent confirmed pivot lows" compares wiggle-to-wiggle: any
      minor pivot low between the two swing lows (the pullback inside
      the bounce creates one on almost any noisy path) displaces the
      earlier swing, so classic swing-to-swing divergences are
      systematically missed. Expected symptom: near-zero event counts
      in the divergence preset's backtest timeline — CHECK THAT FIRST;
      if confirmed, amend the formula (candidate: most recent pivot
      low vs the LOWEST prior pivot low in the window, or a prominence
      filter) as a spec change with the same strictness discipline,
      and re-run its fixtures. Do not soften ad hoc.

### Explicitly NOT implemented, with reasons (LITERATURE.md records them)

- Diagonal trendlines / channels — outside the horizontal-S/R
  framework; a bad approximation is worse than an honest gap.
- Fibonacci retracement levels — no evidence basis; skipped entirely.
- Congestion-measured price targets — target estimation, not
  screening; belongs to a future trade-plan layer if ever.
- Multi-timeframe sync — already shipped (weekly conditions); Ch. 5
  is validation, not work.

### Vocabulary, fixtures, tests

- [x] Parser vocab: "RSI crossing above 40", "stochastics turning up",
      "bullish divergence", "RSI holding above 60", "staying
      overbought" → persistence. Ambiguity rule: bare "divergence"
      without kind ⇒ parser must ask/refuse, not guess bullish.
- [x] Golden fixtures ≥4 incl. one refusal (bare "divergence").
- [x] Tests ≥14: stochastics hand-check; zero-range NaN; threshold
      cross engineered (incl. NaN-adjacent bar); persistence window
      edge; divergence engineered BOTH kinds (construct: decline to a
      lower price low on visibly weaker momentum ⇒ RSI higher low)
      plus a same-direction control that must NOT match; vectorizer≡
      evaluator consistency for all three new types; preset validation
      (import-time, free); evidence objects present.
- [x] LITERATURE.md: Link (2003) section — thesis, chapter mapping,
      what we implemented vs skipped and why, full citation.

Sized at one Claude Code session; divergence is the risk item — if
its tests fight back, ship the other four conditions/presets and
carry divergence to a follow-up rather than weakening the formula.

## 20. Performance plan (v0.18) — measured 2026-07-13

**Measured baselines** (chat sandbox, 500 synthetic symbols × 1250 bars;
nse_full ≈ ×4): `build_panels` **17.7s** (~35ms/sym; nse_full ≈ 71s) —
called on EVERY CLI invocation (6 call sites) and every webapp cold
start; evaluate-only screens 0.11s (cheap) / 0.6s (S/R); webapp
explain-all pattern 0.17s / 1.5s; one sr call ~1ms. Profile of
compute_panel: no dominant hot spot — ~40 pandas ops of fixed overhead
per symbol. **Diagnosis: recomputation, not computation.** The
INDICATOR_STORE cache has been declared in config since v0.1 and never
implemented; nothing interactive should ever rebuild panels.

### P1 — Indicator store cache (the fix; do first) — COMPLETE (v0.18)

- [x] Persist built panels to data/{universe}/indicators.parquet (long
      format + symbol column). Invalidation key stored alongside:
      prices-store mtime + an `INDICATOR_SCHEMA_VERSION` constant in
      indicators.py (bump whenever compute_panel's output changes — a
      cache-equivalence test guards it: cached-loaded panels must
      equal freshly built ones exactly, so a schema change without a
      bump fails CI). Shipped as `screener/panel_store.py`
      (`SCHEMA_VERSION` there, not `indicators.py` — a JSON sidecar
      next to the parquet, not a column, since the invalidation check
      needs to stay a cheap `os.stat()`, never a parquet read).
- [x] Write-through on `update` (the nightly cron builds the cache;
      interactive paths only ever load). Cold-miss fallback:
      build + write, once. Also wired into `backfill` (not just
      `update`) so the very first screen after a fresh backfill is
      warm too.
- [x] All CLI call sites + webapp `_load_state` route through one
      helper; on cache hit the CLI **skips loading the raw prices
      parquet entirely** (panels + universe meta + benchmark are
      sufficient for screen/backtest/cohorts). Shipped as `cli.py`'s
      `_panels()` wrapping `panel_store.load_or_build()` — 7 CLI call
      sites, not 6 as originally estimated (`cmd_verify` was missed in
      the original count; it still loads `prices` for its own raw
      OHLCV integrity checks regardless of the panel cache).
- [x] **Targets.** Live-verified against the real 500-symbol nifty500
      store: cache hit 10–24× faster than a cold rebuild (absolute
      seconds not comparable to the sandbox baseline above — this
      session hit an unrelated, severe local I/O contention episode
      that inflated every disk operation; the relative speedup and the
      zero-mismatch equivalence check across all 500 real symbols are
      the trustworthy signals). nse_full re-verification and the
      literal <5s/<10s/<2s targets are deferred to whenever nse_full
      is next exercised outside this contended environment. **Real
      trade-off found**: the cache is ~10× the raw price store's size
      (nifty500 measured 20.7MB → 210.9MB — `compute_panel`'s ~48
      derived columns, not a compression problem: `zstd` only saved
      ~6% over `snappy`) — worth knowing on a disk-constrained machine.

### P2 — Parallel rebuild (the miss path)

- [ ] ProcessPoolExecutor over symbol chunks for build_panels
      (spawn-safe module-level worker). Target: nse_full rebuild 71s
      → < 25s on 8 cores. Used by cron write-through and cold miss;
      interactive latency no longer depends on it once P1 lands.

### P3 — Webapp evaluate-first (secondary, measured 2-3×)

- [ ] /api/screen currently computes full evidence for EVERY symbol to
      find near-misses (1.5s @500 S/R). Split: cheap per-condition
      pass/fail pass over all symbols (no evidence strings), then
      explain only displayed rows (matches + near-misses ≤ ~100+15).
      Also removes the evaluator+explainer double-sr for hidden
      symbols. Target: S/R screen @nse_full < 3s after P1.

### P4 — Deliberately NOT doing (recorded)

- Per-symbol micro-optimisation of compute_panel (no hot spot to hit);
  long-format cross-symbol vectorisation (large refactor, unnecessary
  once nothing interactive rebuilds); request-scoped sr memoisation
  (1ms/call — noise); rewriting evaluate in numpy (0.11-0.6s already).

### P5 — Regression harness — COMPLETE (v0.18)

- [x] tests/perf_bench.py (pytest -m perf, excluded from default CI):
      re-times the four baseline numbers on the synthetic 500-universe
      and fails on >2× regression vs recorded baselines; run before
      every version tag. TECHNICAL_DESIGN gains the measured table.
      Three of the "four baseline numbers" got dedicated tests
      (build_panels, cheap-condition screen, S/R-condition screen); the
      fourth ("one sr call ~1ms") was folded into the S/R screen test
      rather than a standalone few-millisecond assertion, which would
      be too timing-noise-fragile to assert reliably — a documented
      simplification, not an oversight. A fourth test was added beyond
      the original four, specific to P1: cache-hit-vs-cold-build must
      be dramatically faster, not just "not slower" — the point of the
      whole exercise.

Sized ~one session (P1+P2+P5 together; P3 separable). **P1 and P5
shipped in v0.18 (2026-07-17/18); P2 (parallel rebuild) and P3 (webapp
evaluate-first) are not yet started** — P1 alone already removes the
dominant cost this item exists to fix, so P2/P3 are follow-ups, not
blockers. The v1.0 gate (Item 18) gains P1 as a hardening prerequisite
— shipping 1.0 with a 70-second CLI screen would be embarrassing.

## 21. Pairs discovery engine (v0.20) — sector-restricted pairs screening ✅ done 2026-07-25 (perf gate MISSED, see note)

**Division of labour (the architecture decision):** the screener
DISCOVERS and MONITORS pairs — formation stats, live z-scores, entry
signals, evidence trails; **pairstrader** (separate repo) owns the
strategy: execution, sizing, stops, P&L. Integration = a CSV export
pairstrader ingests. No pairs P&L backtest here — a light
convergence-rate diagnostic only (below). This is a SEPARATE engine
(screener/pairs.py + its own tab), not a contortion of the
single-symbol DSL: pair conditions don't fit per-symbol evaluation and
forcing them in would damage both.

NOT in the v1.0 gate — first session after the cutover chain.

### Formation (nightly, cached like the panel store)

- [x] Candidate set: same-sector pairs (universe industry data — so
      nifty500 only until nse_full gets sector mapping), both legs
      pass the liquidity gate, and **short-leg-in-F&O constraint**:
      ingest NSE's F&O-eligible list (new fetcher, cached like the
      universe file); a pair is tradeable only if at least one leg has
      single-stock futures (that leg becomes the designated short —
      matches pairstrader's structure). Constraint toggleable
      (`pairs form --no-fno-constraint`, requires `--refresh` to take
      effect on an existing cache — not part of the cache key, same as
      `min_turnover_cr`) but ON by default. Both-F&O-eligible tie-break
      (higher-turnover leg becomes short) is this implementation's own
      resolution, not specified in the locked text.
- [x] Formation window 252 bars. TWO ranking methods, both computed
      from one shared formation table (not two separate pipelines —
      this implementation's own interpretation, since cointegration's
      inputs don't depend on which method the caller ranks by), user
      picks via `rank_pairs(method=...)`: (a) **distance** — SSD
      between normalised cumulative return series (Gatev, Goetzmann &
      Rouwenhorst 2006 — the academically validated rule; caveat tag:
      Do & Faff 2010/2012 show declining profits and cost sensitivity);
      (b) **cointegration** — Engle–Granger: OLS hedge ratio, ADF on
      the residual, p < 0.05 gate (practitioner standard; statsmodels
      pinned in requirements).
- [x] Per surviving pair: hedge ratio, ADF p, SSD rank, **half-life of
      mean reversion** (OU fit on the spread; tradability band 5–40
      bars, outside it flagged), spread mean/σ over formation, and the
      **convergence diagnostic**: of historical |z| ≥ 2 excursions in
      the formation window, the fraction that reverted to |z| ≤ 0.5
      within 20 bars — a screening-quality stat, NOT a strategy
      backtest (no P&L, no costs; pairstrader does that).
- [x] Formation output cached to data/{universe}/pairs.parquet keyed
      on the panel-cache mtime (same sidecar pattern as v0.18) —
      caching itself works correctly (verified: cache hit, schema-
      version-bump invalidation, panel-mtime-change invalidation all
      tested). **Perf gate MISSED, not silently claimed:** measured
      live against the real 500-symbol nifty500 store (7,303 candidate
      pairs), cold formation **110s** (target < 60s), live z refresh
      **2.3-2.6s** (target < 2s) — both re-measured on a quiet system
      to rule out contention noise, both consistently over. Profiled
      root cause: `statsmodels.tsa.stattools.adfuller(..., autolag=
      "AIC")`'s automatic lag search runs ~16-18 OLS fits per pair
      (~88s of the ~110s total, confirmed via cProfile) — inherent to
      the default lag-selection methodology, not a code inefficiency.
      A faster but statistically riskier option (reducing ADF's
      `maxlag` to shrink the search window) was considered and
      explicitly **not** taken without sign-off, since it trades test
      rigor for speed rather than being a pure engineering win —
      exactly the kind of judgment call this project's own discipline
      says to flag, not silently resolve. **Parallelization follow-up
      done 2026-07-26 (v0.20.2):** `ProcessPoolExecutor` across the
      embarrassingly-parallel per-pair loop, correctness-verified by a
      parallel/serial row-for-row equivalence test. Measured back-to-
      back on the real store: 176.87s serial → 116.28s parallel
      (~1.5×) — real and consistent, but this session's own machine
      showed load averages of 14-24 on 4 cores from another concurrent
      process while measuring, so **60s was still not conclusively hit
      under those conditions**; not re-run indefinitely chasing a clean
      number against contention outside this session's control. See
      TECHNICAL_DESIGN.md §12o for the full profiling/measurement
      trail.

### Signal & surfaces

- [x] Live screen: pairs with |z| ≥ entry threshold (default 2.0,
      configurable), direction resolved (long undervalued leg / short
      the F&O leg — if the divergence direction would require
      shorting the non-F&O leg, the pair is shown but flagged
      UNTRADEABLE-THIS-SIDE), days-in-signal, z trajectory.
- [x] Evidence trail per pair, same ledger style: formation stats,
      hedge ratio, half-life, convergence rate, current z with the
      formation mean/σ behind it. Spread sparkline (spread + ±2σ
      bands), pair detail view with both legs' charts.
- [x] Pairs tab in the UI; CLI `pairs form` / `pairs screen`;
      **export**: `pairs export --format pairstrader` → CSV with the
      columns pairstrader ingests. **The exact column schema
      (`PAIRSTRADER_CSV_COLUMNS`) is this implementation's own
      proposal — the "agree the schema in that repo first" step in
      the locked text could not be done this session** (pairstrader is
      a separate repo, no access from here); treat as a draft contract
      until confirmed there.
- [x] Screen-log entries for pair screens (same replay discipline) —
      a separate `data/pairs_screen_log.jsonl`, since pair screens have
      no DSL spec_hash to key on; universe + method + entry_z + as_of
      fully determine the result instead. Survivorship note variant
      (formation on current constituents): not separately implemented
      as a distinct field — this implementation's judgment that it's
      already implied by formation always running against the live
      universe fetch, the same posture every other survivorship note
      in this codebase documents in prose rather than a data field.

### Evidence & tests (≥14)

- [x] LITERATURE.md §11: GGR 2006, Do & Faff decline + costs,
      cointegration-vs-distance honestly compared. No India-specific
      evidence located for either method (stated explicitly, not
      silently omitted — matching this doc's own established honesty
      convention elsewhere). Method tags on every output via
      `pair_evidence()`.
- [x] Engineered cointegrated pair (shared factor + stationary AR(1)
      spread): passes ADF, recovers the true hedge ratio ±10%,
      half-life ±30% of construction, signals at an engineered 2.5σ
      divergence — all verified. Independent random walks fail the
      ADF gate at ≈ the nominal rate (seeded, tolerance band).
      Convergence diagnostic hand-computed on a constructed z path.
      F&O constraint: pair with no F&O leg excluded; wrong-side
      divergence flagged UNTRADEABLE-THIS-SIDE. Cache invalidation on
      panel-store change and schema-version bump. 28 tests total
      (`tests/test_pairs.py`), full suite green (436 tests), live-
      verified against the real store throughout — including one real
      bug (`pairs export` skipping `rank_pairs()`) caught only by live
      verification, not the unit suite; see TECHNICAL_DESIGN.md §12o.

## 22. Resumption & harvest session (v0.21) — after the August gap

**Context for this session:** last push 2026-07-26; today ~2026-08-27.
Every clock matured unobserved: cutover eligibility (~08-03), 20-bar
cohort milestones (~08-07), four weekly reviews (§4 cadence). This
session READS a month of evidence and closes overdue operational
verdicts. It is not a feature build (one small UI item excepted).
Rule for the whole session: **evidence counters over calendar claims**
— every verdict below states what the store actually contains, and no
step assumes the cron ran. Where a decision is Rohit's per the signed
protocol, this session DRAFTS and he confirms; nothing auto-archives.

### A. State audit (do first; everything else depends on it) — done 2026-08-28

- [x] `verify` full report on all three universes: 0 FAILs on
      nifty500/nse_full/nse_etf after remediation below; warnings only
      the already-documented kinds (recent-listing short history,
      known unadjusted-jump caveats, bhavcopy dividend-convention
      diffs). One live symbol flag: `JBCHEPHARM` (nse_full-only)
      genuinely halted/suspended on the exchange side (0 volume,
      frozen price since 2026-07-16, confirmed via a direct yfinance
      query) — not a fetch bug, exactly the case the webapp's
      stopped-updating badge is for. Separately noted: the `refetch`
      CLI command is hardcoded to the nifty500 universe + its price
      store, so it can't force-refetch a nse_full/nse_etf-only symbol
      — a real gap, not fixed this session.
- [x] Cron health / gap inventory, from the stores themselves, not
      memory: **found a real bug, not just staleness** — `update`
      (nothing had run in ~5 weeks) fetched only its old hardcoded
      trailing-10-day window and silently left a hole: nifty500
      missing 2026-08-01→17, nse_full/nse_etf missing
      2026-07-11→08-17. `verify` didn't catch it (none of its 14
      checks test date continuity, only edges). Root cause and fix in
      v0.20.3 (`screener/data_ingest.py`, `incremental_update()`
      now takes `min(store's last date, today − 10 days)` instead of
      a fixed 10-day window), with 3 new regression tests
      (`tests/test_data_ingest.py` — this module had zero coverage
      before, which is how the bug went unnoticed).
- [x] Gap backfilled (one-time remediation fetch for each store's
      specific missing window) and panel caches rebuilt; re-verified
      directly against the raw date index (not just `verify`, which
      can't see this class of bug) — no internal gaps remain on any
      of the three stores as of 2026-08-28. Full suite: 440 passed.
- [x] Cohort store refresh — done 2026-08-28, all three universes,
      read directly from the raw stores (not just `cohort list`, which
      hides mode). **Status × mode:** nifty500 23 total (7
      forward/active, 4 replay/active, 12 replay/completed); nse_full
      14 total (4 forward/active, 10 replay/completed); nse_etf 1
      total (1 replay/active). No `pending` or tombstoned/deleted
      records on any universe yet. The 4 nifty500 replay/active
      records (06-02, 06-30 ×2, 07-14 entries) are correctly walled
      off from the OOS scorecard by mode, same as every other replay
      cohort — **the true forward/OOS-eligible denominator is 7
      (nifty500) + 4 (nse_full) = 11**, not the 11+4=15 raw "active"
      count `cohort list` shows at a glance. **All 11 forward/active
      07-13 cohorts have both 5-bar and 20-bar milestones frozen with
      real per-symbol data; 60-bar is correctly still null** (not due
      until ~2026-10-06 per the clock) — confirmed individually, not
      assumed from one spot-check. Stale-symbol flags: 5 of the 11
      carry 1-2 stale (delisted/suspended, carried-forward-not-dropped)
      symbols each; 6 carry none — expected background rate, not
      reviewed further.
- [x] REVIEW_LOG.md checked for uncommitted local entries: none found
      — `git status` was clean throughout this session before these
      commits; still only the single 2026-07-25 entry.

### B. Bhavcopy cutover verdict (Item 2 closeout) — verdict recorded 2026-08-28

- [x] Computed the actual continuous side-by-side counter from stored
      data (post gap-fix): **N = 18 continuous trading days
      (2026-08-03 → 2026-08-26)** under the "consistent-with-known-
      decay" reading Rohit confirmed — full detail, including the two
      excluded dates and why, in the Item 2 closeout note above.
      **N ≥ 10 — condition met.**
- [ ] **Execution deliberately deferred, not skipped:** Rohit's call
      was to record the verdict only this session. The config flip,
      `delivery` condition + vocabulary + accumulation preset, and
      risk-log entry remain open, explicitly scoped follow-up work —
      not bundled into this session.
- [x] Verdict + evidence counter recorded in the Item 2 closeout note
      above.

### C. Catch-up scorecard review — done 2026-08-28, drafted for confirmation

- [x] One honest catch-up entry in REVIEW_LOG.md, dated 2026-08-28,
      opening line stating plainly: no session touched this repo
      2026-07-27→08-28, cadence lapse named, not backdated as four
      separate weeklies. §A found no local uncommitted entries, so
      this stayed a single catch-up entry rather than becoming a
      normal weekly one.
- [x] Full scorecard read: all 31 active presets (up from 12 on
      07-25) against every forward cohort, both universes. Same 9
      (preset, universe) combinations have a forward cohort as on
      07-25 — no new ones were created during the gap, consistent
      with nothing having run. All 9 tabulated with 20-bar mean
      excess/hit-rate/n in REVIEW_LOG.md, reported as observed, not
      actionable (46/90 days, still well under the floor).
- [x] No `watch` or `retire` verdicts fired anywhere — all 9 read
      `insufficient_evidence`. No stale/deleted cohort anomalies
      beyond the already-documented stale-symbol flags from §A. One
      thing worth naming (not a bug, see REVIEW_LOG.md): 8 of 9
      combos show the same-signed 20-bar excess, but since every
      forward cohort shares the 2026-07-13 entry date, that's one
      market snapshot scored 9 ways, not 9 independent trials — a
      regime-effect caveat, not a false pattern of edges.
- [x] Entry ends with "DRAFT — pending Rohit confirmation" — awaiting
      your sign line, same as every prior protocol decision in this
      doc.

### D. The one code item: v0.11 sidebar — done 2026-08-28

- [x] **Minimal nav strip**, scoped down from the original Item 11 spec
      by explicit choice: the 7 buttons that used to sit inline in the
      query row (recent screens, watchlist, save as my screen, manage
      my screens, dashboard, cohorts, pairs) now live in a persistent
      `<nav class="sidebar">`, driving the exact same show/hide panels
      — no new responsive/breakpoint system, no URL routing (the app
      had zero responsive breakpoints before this and still has none;
      that's a separate, larger effort if ever wanted). `web/
      index.html`/`app.css`/`app.js`. Active-state highlighting added
      (amber text/border on the open panel's nav item) — required a
      small correctness fix along the way: five `toggle*()` functions
      previously set `.textContent` directly on the button, which
      would have destroyed the new icon+label `<span>` structure;
      replaced with `classList.toggle("active", ...)`, and `resetAll()`
      updated to match. Native `<button>` elements throughout, so
      keyboard Tab/Enter activation needed no `onCardKey` wiring —
      confirmed via a live Playwright check (focus → Enter → panel
      opens → active class set), not assumed. All 6 Playwright
      baselines regenerated and passing; live-verified in a real
      browser via demo mode, including the widest view (a 6-match
      results table with near-misses) to rule out overflow at the
      narrower main-canvas width.

### E. Sequencing refresh (in this session's commit)

- [ ] Rewrite the SEQUENCING block from post-session reality: what the
      verdict was, what the scorecards showed, what remains to v1.0
      (comparison run — hypotheses doc; 15-B — archaeology; gate
      amendment — Rohit's one-line confirm, still pending since 07-21),
      next review date, 60-bar milestone clock (~2026-10-06 for 07-13
      entries, counter: 60 bars).

**Explicitly NOT this session:** comparison run (hypotheses doc still
missing), 15-B membership (archaeology still missing), any preset
archival (protocol floor not reached), pairs work (pairstrader schema
confirmation still pending in that repo).

## 23. Information-discreteness momentum (v0.21) — done 2026-08-31, from Beckmeyer & Wiedemann (2025)

Source review 2026-08-28 (chat): CMM (J. Banking & Finance 2025) read
in full. **CMM itself: NOT implemented** — three recorded reasons:
(1) needs 153 accounting+market characteristics we don't have;
(2) the paper's OWN ablation (Table 15) shows returns-only CMM
(Sharpe 0.38) underperforms even standard momentum (0.49) — a
price-only replication is foreclosed by the authors' evidence;
(3) a learned opaque weighting violates the explainability contract.
Also recorded: their Appendix A shows event-day-only momentum signals
(earnings/jump/Q95 days alone) all underperform — the cheap shortcut
is tested and dead. **Adopted instead: information discreteness (ID)**
— Da, Gurun & Warachka (2014) "frog in the pan", the one proxy
surviving all controls simultaneously in the paper's Table 6 Panel B,
with three independent sources (Da 2014 US; Goyal-Jegadeesh-
Subrahmanyam 2024 international; this paper). Mechanism: momentum
delivered continuously (drip) persists; momentum delivered in
discrete jumps fades.

- [x] **Panel field `info_discreteness`** — done 2026-08-31, over the
      momentum formation window (t−252..t−22, matching mom_12_1 via
      the identical `.shift(21)`): ID = sign(mom_12_1) ×
      (id_neg_frac − id_pos_frac), computed on daily close-to-close
      returns in the window; zero-return days count in neither bucket
      (falls out naturally from `.rolling().mean()` on a boolean
      comparison — no special-casing needed); NaN until the window is
      full. `id_pos_frac`/`id_neg_frac` also registered as their own
      screenable fields.
- [x] **Preset `continuous_momentum`** — rs_percentile ≥ 80 (reuse
      the momentum_12_1_leaders gate) + info_discreteness ≤ −0.05
      (pre-registered threshold: Da et al.'s favourable-tail sign
      convention; not tuned). **No new condition type**: `compare`
      already handles any registered field generically (same
      reasoning as delivery screening, Item 22) — zero changes to
      evaluator.py/explain.py/backtest.py. Evidence object: basis
      academic ×3 sources; see LITERATURE.md §12 for the full finding
      and caveat.
- [x] Vocabulary ("steady gainers", "continuous momentum", "gradual
      uptrend without jumps"), 2 golden fixtures, vectorizer (already
      covered generically by `compare`'s existing vectorized path),
      hand-computed ID tests on an engineered all-positive-days case
      and a steady-vs-jump-path contrast (same-signed momentum,
      dramatically different ID). **Scoped down, recorded honestly:**
      the dedicated "%pos/%neg days" explainer wasn't built — it would
      need field-specific special-casing inside the generic
      `_ex_compare()`, a pattern with no precedent anywhere in
      `explain.py` (every existing explainer special-cases by
      condition *type*, never by which field a generic condition
      references). `id_pos_frac`/`id_neg_frac` are still computed and
      screenable, so the richer evidence text is a small, isolated
      follow-up if wanted, not lost. See TECHNICAL_DESIGN.md §12p.
- [x] **Pre-registered backtest hypothesis, run 2026-08-31 — REJECTED
      on both universes.** "continuous_momentum beats
      momentum_12_1_leaders on 20-bar mean excess net": nifty500
      **-0.14% vs. +0.41%** (baseline wins by 0.55pp), nse_full
      **+0.24% vs. +0.25%** (essentially tied, baseline marginally
      ahead). Not spun: the ID filter does not (yet) improve on the
      plain momentum gate in this in-sample event study — the
      rs_percentile threshold's own sensitivity grid additionally
      flagged it as curve-fit-prone on nifty500. Results recorded in
      both presets' evidence objects (`presets.py`). The forward
      cohort tracker, not this backtest, is the real out-of-sample
      test — both presets stay `status: active`, nothing archived on
      one in-sample negative result.
- [x] LITERATURE.md §12: full entry — CMM reviewed-and-declined with
      the three reasons + the two dead-shortcut tables cited; ID adopted
      with construction + all three sources.

## 24. Post-resumption closeout (v0.21.y) — small batch

- [x] **`verify` date-continuity check — done 2026-08-31.** New 15th
      check (`verify.check_date_continuity()`), wired into
      `verify_store()`: the benchmark series (a full 5y re-fetch every
      `update`, so gap-risk-free itself) is the reference trading
      calendar; a date only "should" have a bar for a symbol within
      that symbol's own `[first, last]` window. >5% of eligible
      symbols missing a date simultaneously → FAIL, explicitly named
      as the v0.20.3 failure class in the message; a smaller scattered
      count → WARN (per-symbol staleness, e.g. a real trading halt).
      7 new tests (synthetic store-wide gap → FAIL naming v0.20.3;
      recent-listing pre-IPO dates correctly not flagged; isolated
      single-symbol gap → WARN not FAIL). Live-verified against the
      real nifty500 store: correctly PASSed the store-wide check,
      WARNed on 49 isolated cells across 8 symbols — one (AEGISLOG,
      missing 2025-02-01) hand-traced to a real NSE special Saturday
      Budget-Day session, confirming genuine gaps, not false
      positives. See TECHNICAL_DESIGN.md §4a. 456 tests total, green.
- [x] **nse_etf's residual date-continuity FAIL — investigated
      2026-08-31, reconfirmed 2026-12-06, documented as an accepted
      limitation, not an open bug.** `verify --universe nse_etf`
      correctly FAILs on 5 historical dates (worst: 2025-10-24, 20/27
      eligible ETFs missing, including NIFTYBEES/BANKBEES). Confirmed
      via a **direct live yfinance query** (not just the local store)
      that Yahoo Finance itself has no 2025-10-24 row at all for
      NIFTYBEES — while the Nifty 50 index (`^NSEI`) traded normally
      that day with real volume, ruling out a market-wide closure. A
      full fresh re-backfill (2026-08-31) did not close the gap, and
      it's still exactly 5 dates on a from-scratch re-verify 3 months
      later (2026-12-06) — both rule out a transient fetch glitch;
      this is Yahoo's own historical record lacking the data, not
      fixable by refetching. Separately, 3 of the 36 originally-
      curated ETFs (`SETFNIF50`/`SETFNIFBK`/`SETFNN50`, all SBI
      products) no longer appear in NSE's live listing at all — a
      genuine delisting/consolidation caught by the same backfill, not
      a bug. **Structural note, not a defect:** nse_etf's small
      eligible-symbol count (27-36) makes the check's 5%-of-symbols
      threshold far more sensitive than for nifty500/nse_full (500+),
      where the same absolute handful of genuinely-affected names
      would never cross 5%. The threshold is doing its job correctly;
      this is an inherent property of applying a percentage threshold
      to a much smaller denominator. **Decision: document and leave
      as-is** — the check's behavior/threshold is unchanged, no
      further remediation is possible via more fetching, and a FAIL on
      `nse_etf` specifically for these 5 dates should be read as this
      confirmed, accepted case going forward, not re-investigated from
      scratch each time it recurs.
- [x] **Full cohort-store refresh pass** on all three universes —
      **already done** (commit `58ea3b4`, same day as this patch's
      own base commit): this bullet's premise (Item 22 §A left
      nifty500 spot-checked only) is stale — that was true of the
      first §A pass in `a7dff7d`, but a same-day follow-up completed
      the full nifty500/nse_full/nse_etf status×mode tabulation and
      individually confirmed all 11 forward cohorts' 5-/20-bar
      milestone freezes before this patch was drafted. Recorded here
      so a future read of this checklist doesn't re-do finished work.
- [x] **§C sign-off — signed 2026-12-06.** The 08-28 catch-up entry's
      DRAFT line replaced with Rohit's sign line in REVIEW_LOG.md:
      all 9 combinations' insufficient_evidence verdicts confirmed, no
      archival action required, the regime-effect caveat accepted
      as-is.
- [ ] **Cutover execution session — gated on Rohit's explicit
      go-ahead, per the recorded design (0237934):** PRIMARY_SOURCE
      toggle + load_prices() fallback path + per-call-site identical-
      behaviour confirmation at the default + rollback note; flip
      only after all call sites confirmed; seed delivery-preset
      cohorts (accumulation_delivery) the same day the flip lands.
- [ ] Rohit-gated, unchanged: comparison-run hypotheses doc → run
      session; membership archaeology → 15-B build. **Then TAG v1.0**
      (gate per confirmed amendment: comparison run + membership;
      sidebar and P1 already landed).

## 25. Full-coverage cohort seeding (2026-12-06) — closing the cohort-creation gap

**Found while reading the 2026-12-06 scorecard review** (REVIEW_LOG.md):
the 07-13 seeding only ever covered 5 of the 33 presets active today —
`support_50ema_uptrend`, `momentum_12_1_leaders`, `minervini_stage2`,
`flat_base_52w`, `support_20ema_strong_trend`. The other 28 — every
Link (2003) preset, every sector/RS preset, and both presets built
later (`continuous_momentum`, `accumulation_delivery`) — had **zero**
forward cohort tracking, ever. Not a deliberate scope decision, an
oversight: nothing had run `cohort create` on them since each was
shipped.

- [x] **Seeded a forward cohort for every active preset × every
      universe it validly applies to** (sector-dependent presets
      correctly excluded from `nse_full`/`nse_etf`, which lack sector
      data — same `_preset_universes()` logic the preset dropdown
      already uses). 95 (preset, universe) combos attempted: **77
      cohorts created**, 18 legitimately skipped (0 matches on
      today's as-of — mostly on the small 33-symbol `nse_etf`
      universe, where several niche patterns simply don't fire), 0
      errors. One script calling `evaluator.run_screen()` +
      `cohorts.create_cohort()` directly (the same functions
      `cli.py`'s `screen`/`cohort create` commands call) with each
      universe's panels/prices/benchmark loaded once, not 190
      separate CLI subprocess invocations.
- [x] All 77 created with `status: pending` (`entry_date: null`) —
      correct, not a bug: a forward cohort's entry is the next trading
      bar after creation, and no bar past 2026-12-04 exists yet
      (weekend). They resolve to `active` with a real `entry_date`
      automatically on the next `update`, the same mechanism every
      prior forward cohort already used (`cohorts.py`'s
      pending→active advance) — no separate activation step.
- [x] **Monthly recurring cadence established** (ROADMAP §12) so this
      gap doesn't reopen the way the original July batch silently did
      for five months: re-run this same full-coverage seeding monthly,
      building genuinely time-diversified samples (a different market
      snapshot per batch) toward the signed ≥6-cohort floor — the
      2026-12-06 scorecard review found elapsed time alone can never
      satisfy that floor without new cohorts actually being created.
      Not yet promoted to a standing `cli.py` subcommand (the
      one-time script is in session scratch space, not the codebase);
      worth doing if the monthly habit sticks, not built speculatively
      ahead of that.

## 26. Market-cap tier segmentation (v0.22) — done 2026-12-06

**User request:** large/mid/small-cap stocks should get specialized
filters instead of one common filter set, since cap tiers behave
differently (liquidity, volatility, momentum persistence).

- [x] **`cap_tier` modelled as a classification field within the
      existing `nifty500` universe** (confirmed with the user — not
      three new registered universes; large+mid+small, 100+150+250,
      is a strict partition of stocks nifty500 already tracks, so new
      universes would just duplicate price/indicator storage). Exact
      architectural mirror of `sector`/`industry` end-to-end: see
      TECHNICAL_DESIGN.md §12q.
- [x] **Data source**: NSE's own Nifty 100 / Midcap 150 / Smallcap 250
      constituent CSVs, same archive URL family `NIFTY500_URL` already
      uses. SEBI circular SEBI/HO/IMD/DF3/CIR/P/2017/114 basis, not an
      invented threshold.
- [x] Threaded through `dsl.py`, `evaluator.py` (including
      `_cross_sectional_context`'s 4-tuple return and every caller —
      `webapp.py`'s 3 call sites, `backtest.py`'s independent
      vectorized engine at 2 entry points), `explain.py`, `parser.py`
      vocabulary, and `presets.py`'s generalized universe-restriction
      logic.
- [x] **Three new presets**: `large_cap_quality_trend`,
      `midcap_momentum_breakout`, `smallcap_momentum_liquid` — each
      grounded in Hong, Lim & Stein (2000)'s momentum-weakens-with-size
      finding plus India-specific size-premium evidence (LITERATURE.md
      §13), with an honest caveat (Vasishth & Sehgal 2021's
      market-cap-drift sensitivity; no India study combining size and
      momentum was located).
- [x] 22 new tests (485 total, green): DSL validation, `cond_cap_tier`
      hand-computed + NaN-fails-closed, `cap_tier_data_gap_warning`,
      a universe-level three-CSV-merge test, and a preset-level
      AND-logic test per new preset (engineered universes where an
      identical profile differs only in tier). 3 new golden-harness
      fixtures.
- [x] **Live-verified against the real nifty500 store**: force-refresh
      produced exactly the expected 100/150/250 split; RELIANCE, TCS,
      HDFCBANK, and INFY all correctly land in `large`. The three new
      presets produced sane, non-degenerate match counts against real
      data (2026-12-04 as-of): `large_cap_quality_trend` 26/100,
      `midcap_momentum_breakout` 1/150 (a narrow breakout+volume+RS
      conjunction, same rarity as this book's other breakout presets),
      `smallcap_momentum_liquid` 51/250. Confirmed `cap_tier` is
      all-NaN on both `nse_full` (2,429 symbols) and `nse_etf` (33
      symbols) after a force-refresh, and that a `cap_tier` screen
      against `nse_full` prints the loud data-gap warning and an
      honest 0 matches rather than a silent, confusing zero.

## 27. Web UI density/structure revamp (v0.23) — done 2026-12-06

**User request:** "Lets revamp the UI. It is very messy" — clarified to
a full pass across every screen, fixing information density/structure
while keeping the existing dark "ledger" visual language (no reskin).

- [x] **Confirmed the two recurring causes of the mess** before touching
      code: unbounded flat lists with no search/filter/pagination (the
      cohorts panel was the worst case — ~45 cohorts dumped as one
      continuous block, visually confirmed via a live Playwright check
      earlier the same session), and duplicated inline-style markup
      across nearly every JS-rendered table/form (three different,
      unintentional table font sizes — 12px/11.5px/12.5px — and the
      `.asof` CSS class, meant for one "as of date" input, repurposed
      as a generic form-field label everywhere else).
- [x] **Shared CSS primitives** (`web/app.css`): `.dtable` (one table
      styling for all ~8 data tables that previously hand-coded their
      own), `.field`/`.formrow` (replaces the repurposed `.asof` /
      repeated inline `flex-wrap` form rows), `.panel-toolbar` (search
      box + filter chips, generalizing the sector-chip interaction
      already used by the results view).
- [x] **Single-open-panel navigation**: the six sidebar-triggered panels
      (recent screens, watchlist, my screens, dashboard, cohorts, pairs)
      could previously all be open at once despite the sidebar reading
      as single-select nav. A shared `ALL_SIDE_PANELS` list +
      `openOnlyPanel()` helper now closes the other five whenever one
      opens — also fixed a pre-existing gap where `resetAll()` never
      closed the pairs panel.
- [x] **Cohorts panel rework** (the worst offender): search box (name /
      id / spec summary), status filter chips (pending / active /
      completed / replay-only), pagination (15 at a time, "show more"),
      and per-row spec-summary text trimmed to ~44 chars with the full
      text in a tooltip instead of printed in full on every row. Same
      search treatment applied to recent screens, watchlist, my screens,
      and pairs (plus pagination on recent screens and pairs, the two
      other lists that can grow unbounded).
- [x] Applied `.dtable`/`.field` across every table/form that previously
      hand-coded its styling: allocate (form + 2 result tables), backtest
      (horizon + sensitivity tables), cohort detail/scorecard/contributors
      tables, pairs table, dashboard batch table.
- [x] 497 tests green (1 pre-existing test updated — `TestResetButton`
      asserted the old inlined button-id list verbatim; now asserts the
      shared `ALL_SIDE_PANELS` constant it was refactored to use, which
      also closed the pairs-panel gap above). Visual-regression baseline
      (`web/visual/`) regenerated for the 3 views whose markup changed
      (dashboard, allocate, watchlist) — reviewed each diff before
      accepting; the other 3 baseline views (define, results, modal)
      were untouched and passed unchanged.
- [x] **Live-verified** against the real nifty500 store via demo mode
      (`SCREENER_FORCE_DEMO=1`) and an ad hoc Playwright script: cohorts
      panel showed 15 of 55 cohorts with a working search-to-zero and
      status-chip filter; opening the pairs panel correctly closed the
      cohorts panel (and vice versa); allocate's form and result tables
      rendered correctly with the new shared classes. Zero browser
      console errors throughout. Test artifacts cleaned up afterward.

## 28. Visual polish + client-side routing (v0.24) — done 2026-12-06

**User requests:** "Make it professional website" (visual-polish pass,
scoped to "polished trading terminal" — keep the dark/dense/monospace
identity, elevate type hierarchy/spacing/micro-interactions, no reskin),
followed by "Could you make each section opening in separate page
instead of single page on top of each other."

- [x] **Brand + typography polish**: new SVG brand mark, tagline, and
      restructured header (`web/index.html`/`app.css`); a `.sectitle`
      section-heading class distinct from `.eyebrow` field labels;
      hover/focus transitions and a `panelFadeIn` keyframe for
      panel/page entrances — all `prefers-reduced-motion`-safe. No new
      shadows/elevation added (the ledger-style UI stays flat by design).
- [x] **Client-side routing** (History API): the six sidebar sections
      (recent screens, watchlist, my screens, dashboard, cohorts, pairs)
      are now genuinely separate `.page` views with their own URLs
      (`/recent`, `/watchlist`, `/my-screens`, `/dashboard`, `/cohorts`,
      `/pairs`) instead of toggled `<div>`s stacked inside the
      "Define the screen" query box — this was the root cause of an
      earlier bug report ("it just loads on top of search"). A small
      `ROUTES` table + `navigate(path, {push})` in `web/app.js` swaps
      which `.page` is `.active`; `openOnlyPanel()` is gone, replaced by
      the router's "exactly one active page" model. No new framework,
      no build step, no full reloads — back/forward/refresh/bookmarks
      all work via `popstate` + 6 FastAPI fallback routes in
      `screener/webapp.py` that serve `index.html` for direct navigation.
- [x] 499 tests green, including new `TestClientSideRouting` coverage
      (all 6 routes 200 + serve the SPA shell; router/page markup wired
      up). Visual-regression baseline regenerated for `dashboard` and
      `watchlist` (now full-width, having moved out of the padded
      `.qbox`) — reviewed each diff before accepting; `define`/`results`/
      `modal`/`allocate` already reflected the polish pass and were
      unchanged by routing.
- [x] **Live-verified** via Playwright against a separate demo-mode
      instance (the user's own live server was occupied on :8501, left
      untouched): clicking every sidebar item changes the URL and shows
      only that page; back/forward navigate between visited pages;
      direct navigation to `/pairs` (simulating a refresh or shared
      link) renders the pairs page, not home; clicking the brand/logo
      returns to `/`. Zero console errors throughout. Test artifacts
      cleaned up afterward.

## 29. Cohort scorecard — a bar-count-independent "current" row (2026-12-07)

**User question:** "In the cohorts, currently it fills only 5, 20 and 60
bars. Lets add one more column where it fill to the date doesnt matter
how many bars" — clarified via AskUserQuestion to the IS-vs-OOS
scorecard table specifically (not the per-cohort detail view, which
already had a per-symbol "Current" column).

- [x] `screener/cohort_perf.py` gained `aggregate_current_scorecard()`:
      same mean/median/hit-rate-on-excess-net shape as
      `cohorts._aggregate_scorecard_horizons()`, but computed from each
      forward cohort's live entry-to-latest-bar window
      (`evaluate_performance(..., end_date=None)`) instead of a frozen
      5/20/60-bar milestone — a cohort contributes the moment it has
      any bar past entry, not only once it ages into a fixed horizon.
- [x] `cohorts.scorecard()` wires this in as a new `current` field
      (lazy-imports `cohort_perf` to avoid a circular import, since
      `cohort_perf` already imports `cohorts`) — explicitly **not**
      folded into `_retirement_verdict`, which stays keyed on the
      signed T1 60-bar milestone (a live, still-drifting number would
      make a retirement verdict flap).
- [x] Scorecard UI (`web/app.js`) and CLI (`cli.cmd_scorecard`) both
      gained a 4th row ("current (to date)") alongside the three
      horizon rows — IS column shows "no fixed-horizon equivalent"
      since backtests don't have a to-date analogue.
- [x] 500 tests green: 2 new cohort-level tests (aggregate correctness
      with ≥20 names; a young-cohort case where all three horizons are
      still "insufficient"/pending but the to-date row already
      populates), plus an API-shape assertion.

## 30. UI-triggered data update (2026-12-07)

**User question:** after being told data freshness requires manually
running `python -m screener.cli update` (ROADMAP §12's nightly-cron
item is still unchecked — not yet automated), "Could you add this
functionality in UI itself?"

- [x] `screener/panel_store.py` gained a public `write_through()`
      (the write-through-panel-cache logic `cli.py` had as a private
      `_write_through_panel_cache`, now shared — `cli.py` delegates to
      it instead of keeping its own copy).
- [x] `POST /api/data/update` (`screener/webapp.py`) runs the same
      incremental refresh `cli.cmd_update` does
      (`universe.fetch_universe` → `data_ingest.incremental_update` →
      `fetch_benchmark` → `panel_store.write_through`) in a background
      thread — an incremental update can take ~30s (nifty500) to
      several minutes (nse_full), far too long to hold open inside one
      HTTP request. `GET /api/data/update` reports `{running, result,
      error}` for the UI to poll. Refuses with 409 in demo mode, if no
      price store exists yet (points at `backfill` instead — a much
      longer one-time job deliberately left to the CLI), or if an
      update is already running.
      `_load_state()`'s existing mtime-based self-invalidation (§6)
      means nothing here needs to manually bust the webapp's own
      cache — the next read after the background thread finishes just
      sees a new mtime and rebuilds.
- [x] Header gained a "⟳ update data" button next to reset
      (`web/index.html`/`app.js`) — hidden in demo mode (nothing real
      to update), starts the job and polls every 2s, toasts the result
      or error, and re-resolves `/api/status` on success so the as-of
      date updates without a page reload. A page load/refresh mid-update
      resumes polling (and will still toast on completion) without
      ever re-showing a stale past result.
- [x] 500 tests green: `TestDataUpdateEndpoint` (demo-mode refusal,
      no-store refusal, a mocked successful run polled to completion,
      and a concurrent-start rejection using a `threading.Event` to
      hold the background thread open deterministically).
- [x] **Live-verified** via Playwright: confirmed the button is hidden
      on a demo-mode instance and correctly visible (read-only — no
      click, since that would trigger a real fetch against the user's
      real data) on the user's own already-running live server. A real
      end-to-end NSE/Yahoo fetch could not be exercised from this dev
      session (this environment has no outbound access to either,
      consistent with README's own "NSE and Yahoo block datacenter
      IPs" note) — the button's success path is otherwise covered by
      the mocked backend test above.

## 31. Cohort loading performance fix (2026-12-07)

**User report:** "Cohort loading now takes a lot of time. Can we make
it faster and efficient?" — a regression introduced by Item 29's
"current" row, which gave every active cohort its own universe-wide
baseline scan on top of the ones already done per-milestone.

Three fixes, found in sequence as each one's own measurement exposed
the next real bottleneck underneath it — no change to methodology
anywhere (forward returns, liquidity filter, baseline averaging, the
trading calendar itself are all byte-for-byte unchanged; nothing here
touches the frozen 60-bar milestone or the T1 retirement verdict):

- [x] **Dedup within one pass.** `backtest.compute_baseline()` scans
      every symbol in the universe (forward returns + liquidity, per
      horizon) and was being called once per active cohort with an
      unfrozen milestone — 32 redundant calls for one `list_cohorts()`
      pass on the real `data/nifty500` store (55 cohorts). `cohorts.
      refresh_cohort()` gained an optional `_baseline_cache` dict;
      `list_cohorts()` creates one and shares it across every cohort it
      refreshes, cutting this to 1 call per pass.
      `cohort_perf.evaluate_performance()` gained the matching optional
      `daily_baseline` parameter, and `aggregate_current_scorecard()`
      (the Item 29 "current" row) computes it once up front instead of
      once per cohort. Every existing direct single-cohort caller
      (including the whole prior test suite) omits the new parameters
      and is unaffected — they default to `None` and reproduce prior
      behavior exactly.
- [x] **Process-wide memoization of the two baseline functions.**
      Fixing the call count alone wasn't enough — the 1 remaining
      `compute_baseline` call still measured 223.66s standalone on a
      cold run. `backtest.compute_baseline()` and `daily_baseline_returns()`
      gained a bounded FIFO cache (`_BASELINE_CACHE`/`_DAILY_BASELINE_CACHE`),
      keyed like the existing `cross_section._CACHE` precedent
      (`id(panels)` combined with `frozenset(panels)`, since `id()`
      alone can collide with an unrelated, GC-reused dict address) plus
      the symbol set / horizons / `min_turnover_cr`.
- [x] **The real dominant cost: `common_dates()`, not `compute_baseline`.**
      Re-measuring end-to-end `list_cohorts()` after both fixes above
      still showed 274.80s cold / 145.55s on an immediate repeat call —
      nowhere near free, even though `compute_baseline` itself now hit
      its cache in 0.000s. cProfile pointed at the real cause:
      `backtest.common_dates()` (`set().union(*(p.index for p in
      panels.values()))`) iterates every symbol's `DatetimeIndex`
      element-by-element — slow per element in pandas — and
      `cohorts._milestone_reached()`/`_signal_date()` call it on the
      *full universe* `panels` dict once per horizon per active cohort,
      not once per pass. 56.5 million `DatetimeIndex.__iter__` calls,
      ~200s of a ~206s profiled `list_cohorts()` run — the actual
      bottleneck this whole item was chasing. Gave `common_dates()` the
      same FIFO-cache treatment (`_COMMON_DATES_CACHE`, same
      `id(panels)`+`frozenset(panels)` key); safe to share the cached
      object across callers since `pd.DatetimeIndex` is immutable.
      **Measured fix**: cold `list_cohorts()` 274.80s → 11.94s, warm
      (repeat) 145.55s → 0.12s.
- [x] `webapp._load_state()` clears all three new caches
      (`_BASELINE_CACHE`, `_DAILY_BASELINE_CACHE`, `_COMMON_DATES_CACHE`)
      on rebuild, mirroring its existing `cross_section._CACHE.clear()`
      — belt-and-suspenders on top of the `frozenset` key, which alone
      already rules out a collision.
- [x] Tests: `TestListCohortsPerformance` (`test_cohorts.py`),
      `TestAggregateCurrentScorecardPerformance` (`test_cohort_perf.py`)
      — spy-based call-count assertions proving the dedup.
      `TestBaselineCaching` (`test_backtest.py`, 4 tests) and
      `TestCommonDatesCaching` (`test_backtest.py`, 3 tests) —
      cache-hit, distinct-`panels`-object non-collision, and
      distinct-key (`min_turnover_cr` / symbol set) non-collision.
- [x] Full suite green after all three fixes landed: 515 passed, 2
      deselected.
- [x] Re-measured end-to-end against the real nifty500 store at each
      stage, not just asserted — the numbers above are what actually
      moved, not a projection.

## 32. Four consolidation/contraction condition types (2026-12-08)

**User request:** "Could you do research on consolidation signals? I
want to add couple of them" — researched (web search + reading
LITERATURE.md family #8), presented 4 candidates with sourcing via
AskUserQuestion, user selected all 4. Mid-implementation, discovered
`inside_bar` and a fixed `nr7` candle pattern already existed
(presets, tests) — flagged to the user, who chose to drop the
duplicate standalone `inside_bar` type and keep a generalized
`narrow_range` (the other 3 had no overlap).

None of these are academically validated (confirmed via research —
even the most rigorous independent test of the Bollinger-squeeze
construction found no result surviving multiple-comparisons
correction). Same honest "practitioner, unvalidated" label as the
existing family #8 entries (LITERATURE.md).

- [x] **`narrow_range`** (Crabel's NR-n, generalized beyond the fixed
      `nr7` candle pattern): `{"bars":N}`, self-relative to the stock's
      own recent volatility. Cheap, vectorized
      (`backtest._vec_narrow_range`).
- [x] **`ttm_squeeze`** (John Carter): Bollinger Bands fully inside a
      Keltner Channel — two new indicator fields (`kc_upper`/`kc_lower`,
      EMA20 +/- 1.5x a dedicated ATR(20), `config.KC_MULT`/
      `KC_ATR_PERIOD`), genuinely different from the existing
      `bb_squeeze`'s single-indicator percentile check. `{"state":
      "on"|"fired"}` — "fired" is the release (was squeezed last bar,
      not now). Cheap, vectorized (`backtest._vec_ttm_squeeze`).
- [x] **`vcp`** (Minervini's Volatility Contraction Pattern): 2+
      progressively shallower pullback legs still basing near the top,
      reusing `sr.find_pivots` exactly like `divergence` does. Closes a
      gap family #7 already named but never implemented. Expensive
      (pivot search per bar) — stride-grid sampled via the existing
      `evaluator.cond_vcp` directly, no separate vectorizer, same
      pattern as `divergence`/`near_support`.
- [x] Two new presets: `vcp_breakout` (Minervini stage-2 template + vcp
      + breakout-on-volume — the book's own trigger rule, finally
      implemented) and `squeeze_release` (ttm_squeeze fired + volume
      confirmation + uptrend — Carter's momentum-histogram confirmation
      substituted with `volume_spike`, a stated deviation).
- [x] `kc_upper`/`kc_lower` added to `KNOWN_FIELDS`; full DSL
      boilerplate (validation, canon defaults, English echo) for all 3
      types; `_EXPLAINERS` entries (`explain.py`) so the per-condition
      evidence view works for all 3; NL-parser vocabulary
      (`parser.py`) and 3 new golden-query fixtures.
- [x] LITERATURE.md family #8 extended with all 3 constructions and
      their sourcing (Crabel 1990, Carter 2005, Minervini 2013 added to
      Sources cited).
- [x] Tests: per-condition correctness + DSL validation/echo +
      explainer smoke tests (`TestNarrowRange`/`TestTTMSqueeze`/`TestVCP`,
      `tests/test_evaluator.py`), the CRITICAL vectorizer-consistency
      acceptance test for all 3 (`TestConsolidationVectorizerConsistency`,
      reusing `backtest.verify_vectorizer_consistency`).
- [x] **Bug caught by real-data verification, not tests:** a manual
      smoke test against the live nifty500 store threw
      `KeyError: 'kc_upper'` on `ttm_squeeze`. Root cause:
      `panel_store.py`'s `SCHEMA_VERSION` cache-invalidation constant
      wasn't bumped when `kc_upper`/`kc_lower` were added to
      `indicators.compute_panel()`, so the real store kept serving its
      pre-existing cached panel (built under the old schema) with the
      new columns silently missing — no test caught this because every
      test builds its own panel directly, never going through
      `panel_store.load_or_build`'s cache-HIT path. Fixed by bumping
      `SCHEMA_VERSION` 3 -> 4. Re-verified after the fix: full
      `pytest tests/` green (539 passed), and a real-store smoke test
      gave sane match counts — `narrow_range` 103/500, `ttm_squeeze on`
      87/500, `ttm_squeeze fired` 12/500, `vcp` 121/500,
      `vcp_breakout` 1, `squeeze_release` 1.

## 33. Simple "trading in a range" preset + two real tight_range bugs (2026-12-09)

**User request:** "Could you add some simpler screen to find out stocks
trading in range" — the existing range-related presets
(`flat_base_52w`, `nr7_squeeze`, `weekly_squeeze`) all bundle
`tight_range`/`narrow_range` with a trend/52w-high/squeeze filter; none
exposes the plain condition on its own.

- [x] New preset `trading_range` ("Stocks trading in a range", group
      "Breakouts"): just `{"type":"tight_range","bars":15,
      "max_range_pct":10}` — no direction, no breakout trigger, no 52w
      filter. 39 presets total.
- [x] **Bug #1, found live, not by tests**: screening it against the
      real nifty500 store 500'd with `ValueError: Out of range float
      values are not JSON compliant: nan`. Root cause: `evaluator.
      cond_tight_range` computed `win["low"].min()`/`win["high"].max()`
      via a plain slice, which silently *skips* NaN rows instead of
      invalidating the window — unlike `backtest._vec_tight_range`'s
      `rolling(bars, min_periods=bars)`, which requires all `bars` bars
      to be non-NaN, and unlike the same-session `narrow_range`
      (ROADMAP Item 32), which already guards this correctly. A stock
      with a missing/stale latest bar (181/500 names had one that day —
      a real, unrelated data-staleness gap, not this bug) could
      "match" on fewer effective bars than requested. Fixed:
      `cond_tight_range` now rejects the window outright if any `high`/
      `low` value in it is NaN, matching the vectorizer's own
      semantics (this also strengthens `flat_base`, which delegates to
      `cond_tight_range`).
- [x] **Bug #2, found live, same crash**: even after fixing bug #1, the
      crash persisted — root cause was actually in `webapp.py`:
      `"close": round(float(last["close"]), 2)` was the one metric
      field that bypassed the `_r()` NaN-safe helper every other field
      in that dict already uses. With a single-condition spec, nearly
      every non-matching symbol becomes a "near miss" (passed
      0-of-(total-1)=0) and still gets its metrics serialized — so any
      symbol with a currently-missing bar crashed the response
      regardless of condition logic. Fixed: `close` now goes through
      `_r()` too.
- [x] 2 new regression tests (`TestConsolidation.
      test_rejects_window_with_nan_bar`, `TestWebAPI.
      test_match_with_nan_close_does_not_crash_json`) — both verified
      to fail on the pre-fix code. Full suite green: 541 passed.
      Live-verified against the real nifty500 store after both fixes:
      133/500 matches, no error.

## 12. Recurring operations (not one-time)

- [ ] Nightly: `update && verify` (cron after 18:30 IST) — set up once,
      then recurring.
- [ ] Quarterly: universe refresh + backfill for rebalance adds;
      `verify` coverage check confirms.
- [ ] **Monthly: full-coverage cohort seeding** — re-run every active
      preset × every universe it validly applies to and freeze a
      fresh forward cohort (see Item 25). Established 2026-12-06 after
      finding the evidence protocol had stalled on one single July
      batch for five months; this is what actually builds the
      genuinely time-diversified sample the signed ≥6-cohort floor
      needs — elapsed time alone cannot satisfy it.
- [ ] Before ANY parser prompt change: live golden harness must be
      N/N. Before ANY DSL change: full pytest (presets validate at
      import — they are the canary).
- [ ] After every feature: README + TECHNICAL_DESIGN + this checklist
      updated in the same commit.

## 13. Deferred (decision recorded, revisit only on demand)

- Nested boolean logic (AND-of-ORs) — parser reliability + evidence
  readability cost; waits for a real query that needs it.
- Monthly timeframe — weekly machinery generalises when needed.
- Intraday — out of scope by design.
- Fundamentals — out of scope by design; parser refuses.
- Live golden-query harness run (`python -m tests.golden_harness`) —
  needs `ANTHROPIC_API_KEY`, not set in the current dev environment.
  Revisit when the key is available; still gates any parser-prompt
  change per §5.
