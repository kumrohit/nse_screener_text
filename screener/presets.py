"""Preset screen library — curated, named DSL specs.

Exposed as a dropdown in the web UI (GET /api/presets), and in the CLI via
`screener presets` / `screener screen --preset <id>`. Every preset is
validated at import time, so a DSL change that breaks a preset fails tests
immediately rather than surfacing as a runtime error in the UI.

Every preset carries an `evidence` object (ROADMAP Item 9):
    {"basis": "academic" | "practitioner" | "mixed",
     "sources": [short citation strings],
     "finding": "one-line summary of what the evidence says",
     "caveat": "the honest limitation, stated plainly"}
Full citations, magnitude, and India-specific evidence live in
LITERATURE.md — this module points back to it, not the reverse. A preset
with no dedicated academic study says so directly rather than inventing
one; `"sources": []` is a legitimate, honest value.

Every preset also carries a `status` (T1 evidence protocol, see
EVIDENCE_PROTOCOL.md), defaulted to `STATUS_ACTIVE` at import time for
any preset that doesn't set one explicitly. `PRESETS` is a Python source
list, not a runtime store — there is no code path that archives a
preset automatically; a human reads a "retire" verdict from
`cohorts.scorecard()`'s `retirement` block during the weekly review and
edits the preset's dict literal by hand to `status=STATUS_ARCHIVED`
with a `retirement_record` attached (validated at import time below,
same fail-fast posture as `dsl.validate()` on the spec).
"""
from __future__ import annotations

from . import dsl, universes
from .evaluator import CAP_TIER_DEPENDENT_TYPES, SECTOR_DEPENDENT_TYPES

STATUS_ACTIVE = "active"
STATUS_ARCHIVED = "archived"

PRESETS: list[dict] = [
    {
        "id": "support_50ema_uptrend",
        "name": "Support at 50 EMA in uptrend",
        "group": "Trend continuation",
        "description": "Pullback to the 50 EMA that held on a closing "
                       "basis, within an established uptrend.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "support_at_ma", "ma": "ema_50",
             "tolerance_pct": 1.5, "lookback": 3},
            {"type": "trend", "direction": "up"}]},
        "evidence": {
            "basis": "mixed",
            "sources": ["Moskowitz, Ooi & Pedersen (2012)"],
            "finding": "The trend filter is grounded in time-series "
                       "momentum (LITERATURE.md §3); the specific "
                       "'pullback to a moving average, held on a closing "
                       "basis' entry timing is a standard practitioner "
                       "overlay with no dedicated academic study of its "
                       "own.",
            "caveat": "No backtest of this exact pullback-entry "
                      "construction has been run against a control group "
                      "(screen backtesting is parked — ROADMAP §3).",
        },
    },
    {
        "id": "support_20ema_strong_trend",
        "name": "Shallow pullback to 20 EMA (strong trend)",
        "group": "Trend continuation",
        "description": "ADX-confirmed trend with a shallow dip to the "
                       "20 EMA — momentum leaders resting.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "range", "field": "adx", "min": 25},
            {"type": "support_at_ma", "ma": "ema_20",
             "tolerance_pct": 1.5, "lookback": 3},
            {"type": "trend", "direction": "up"}]},
        "evidence": {
            "basis": "mixed",
            "sources": ["Moskowitz, Ooi & Pedersen (2012)"],
            "finding": "Same trend grounding as support_50ema_uptrend, "
                       "with ADX added as a practitioner trend-strength "
                       "filter (no dedicated academic study of the ADX "
                       "threshold used here).",
            "caveat": "Shallower pullback + trend-strength filter is a "
                      "narrower screen; not independently validated.",
        },
    },
    {
        "id": "golden_cross",
        "name": "Golden cross",
        "group": "Trend change",
        "description": "EMA50 crossed above EMA200 within the last week.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "cross", "fast": "ema_50", "slow": "ema_200",
             "direction": "above", "lookback": 5}]},
        "evidence": {
            "basis": "mixed",
            "sources": ["Brock, Lakonishok & LeBaron (1992)",
                       "Sullivan, Timmermann & White (1999)"],
            "finding": "Moving-average crossover systems are the class "
                       "BLL (1992) tested and found predictive in-sample "
                       "(LITERATURE.md §4).",
            "caveat": "Sullivan, Timmermann & White's data-snooping "
                      "critique applies directly to crossover rules — "
                      "after-cost, out-of-sample profitability is "
                      "contested. The specific 50/200-day pairing is "
                      "folklore convention, not the exact rule tested.",
        },
    },
    {
        "id": "weekly_up_daily_dip",
        "name": "Weekly uptrend, daily dip",
        "group": "Trend continuation",
        "description": "Multi-timeframe: higher-timeframe trend intact, "
                       "short-term oversold.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "trend", "direction": "up", "timeframe": "weekly"},
            {"type": "range", "field": "rsi", "max": 40}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Multi-timeframe trend/pullback combination; no "
                       "dedicated academic study of this exact "
                       "weekly-trend + daily-RSI construction.",
            "caveat": "Each component (weekly trend, RSI oversold) is a "
                      "standard technical construction; their combination "
                      "here is not independently backtested.",
        },
    },
    {
        "id": "breakout_volume",
        "name": "Resistance breakout on volume",
        "group": "Breakouts",
        "description": "Close above a prior multi-touch swing resistance "
                       "with expanded volume.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "breakout_resistance", "lookback": 5},
            {"type": "volume_spike", "min_ratio": 1.5}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Classic breakout-on-volume construction; no "
                       "dedicated academic study of this exact "
                       "swing-resistance definition reviewed for this "
                       "document.",
            "caveat": "Multi-touch S/R levels are a standard charting "
                      "construction, not a statistically validated one.",
        },
    },
    {
        "id": "trading_range",
        "name": "Stocks trading in a range",
        "group": "Breakouts",
        "description": "Boxed between a tight high/low band over the "
                       "last 15 bars — sideways, no directional or "
                       "52-week-high filter attached. The plain "
                       "range-bound screen; pair with your own judgment "
                       "on direction.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "tight_range", "bars": 15, "max_range_pct": 10}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Consolidation/range-bound pattern (LITERATURE.md "
                       "§8) — widely used charting idiom, no controlled "
                       "academic study establishing predictive power for "
                       "this specific range-width construction.",
            "caveat": "Direction-agnostic by design — being in a range "
                      "says nothing about which way it resolves. "
                      "Explicitly labeled unvalidated in LITERATURE.md.",
        },
    },
    {
        "id": "flat_base_52w",
        "name": "Flat base near 52-week high",
        "group": "Breakouts",
        "description": "Extended tight range close to the highs — the "
                       "classic pre-breakout structure. Watch, don't chase.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "flat_base", "bars": 20, "max_range_pct": 12,
             "max_from_52w_high_pct": 15},
            {"type": "trend", "direction": "up"}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Consolidation-breakout pattern (LITERATURE.md "
                       "§8) — widely used, no controlled academic study "
                       "establishing predictive power for this specific "
                       "range/proximity construction.",
            "caveat": "Explicitly labeled unvalidated in LITERATURE.md — "
                      "pattern-based setups are vulnerable to "
                      "look-elsewhere bias in informal review.",
        },
    },
    {
        "id": "nr7_squeeze",
        "name": "NR7 inside a volatility squeeze",
        "group": "Breakouts",
        "description": "Narrowest range in 7 bars while Bollinger "
                       "bandwidth sits in its bottom quintile — coiled "
                       "for expansion (direction unknown).",
        "spec": {"logic": "AND", "conditions": [
            {"type": "candle", "pattern": "nr7"},
            {"type": "bb_squeeze", "percentile": 20, "lookback": 252}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Volatility-contraction pattern; no dedicated "
                       "academic study reviewed for this document.",
            "caveat": "Direction-agnostic by design — a squeeze predicts "
                      "expansion, not which way. Treat as a watchlist "
                      "trigger, not a directional signal.",
        },
    },
    {
        "id": "inside_bar_uptrend",
        "name": "Inside bar in uptrend",
        "group": "Breakouts",
        "description": "One-bar consolidation within a trend; break of "
                       "the inside bar's range is the trigger.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "candle", "pattern": "inside_bar"},
            {"type": "trend", "direction": "up"}]},
        "evidence": {
            "basis": "mixed",
            "sources": ["Moskowitz, Ooi & Pedersen (2012)"],
            "finding": "Trend filter grounded in time-series momentum "
                       "(LITERATURE.md §3); the inside-bar entry pattern "
                       "itself has no dedicated academic study reviewed "
                       "here.",
            "caveat": "Candlestick pattern efficacy is a generally "
                      "contested area of the literature; not verified "
                      "for this exact pattern in this document.",
        },
    },
    {
        "id": "hammer_at_support",
        "name": "Hammer at swing support",
        "group": "Reversals",
        "description": "Rejection candle printed at a multi-touch "
                       "horizontal support level.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "candle", "pattern": "hammer", "lookback": 2},
            {"type": "near_support", "tolerance_pct": 3.0}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Classic candlestick reversal pattern at a "
                       "charting support level; no dedicated academic "
                       "study reviewed for this document.",
            "caveat": "Candlestick pattern predictive power is generally "
                      "contested in the academic literature net of "
                      "trading costs.",
        },
    },
    {
        "id": "engulfing_washout",
        "name": "Bullish engulfing after washout",
        "group": "Reversals",
        "description": "Engulfing reversal candle with RSI still "
                       "depressed — early mean-reversion signal.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "candle", "pattern": "bullish_engulfing",
             "lookback": 2},
            {"type": "range", "field": "rsi", "max": 40}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Candlestick reversal + RSI oversold combination; "
                       "no dedicated academic study reviewed for this "
                       "document.",
            "caveat": "Same candlestick-efficacy caveat as "
                      "hammer_at_support.",
        },
    },
    {
        "id": "oversold_quality",
        "name": "Oversold above the 200 EMA",
        "group": "Reversals",
        "description": "RSI washed out but the long-term trend is "
                       "intact — dips in leaders, not falling knives.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "range", "field": "rsi", "max": 30},
            {"type": "compare", "left": "close", "op": ">",
             "right": "ema_200"}]},
        "evidence": {
            "basis": "mixed",
            "sources": ["Moskowitz, Ooi & Pedersen (2012)"],
            "finding": "The 'above the 200 EMA' quality filter is the "
                       "same regime-filter grounding as family 3 "
                       "(LITERATURE.md); RSI-oversold as a mean-reversion "
                       "trigger within that regime has no dedicated "
                       "academic study reviewed here.",
            "caveat": "Short-term RSI-based mean-reversion signals are "
                      "not covered by the vetted literature list in "
                      "LITERATURE.md.",
        },
    },
    {
        "id": "near_support_outperformer",
        "name": "At support, beating the Nifty",
        "group": "Relative strength",
        "description": "Sitting on horizontal support while quietly "
                       "outperforming the index over the quarter.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "near_support", "tolerance_pct": 2.5},
            {"type": "rel_strength", "window": 63, "op": ">",
             "value_pct": 0}]},
        "evidence": {
            "basis": "mixed",
            "sources": ["Jegadeesh & Titman (1993)"],
            "finding": "The relative-strength-vs-benchmark leg is loosely "
                       "grounded in cross-sectional momentum "
                       "(LITERATURE.md §1) but uses a raw excess-return "
                       "threshold rather than a cross-sectional "
                       "percentile rank or the 12-1 skip-month "
                       "construction — see momentum_12_1_leaders for the "
                       "literature's exact construction.",
            "caveat": "The support-level component has no academic "
                      "grounding reviewed in this document.",
        },
    },
    {
        "id": "high_momentum_52w",
        "name": "Momentum near 52-week high",
        "group": "Relative strength",
        "description": "Strong-trend names within striking distance of "
                       "new highs.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "range", "field": "pct_from_52w_high", "min": -5},
            {"type": "range", "field": "adx", "min": 25},
            {"type": "rel_strength", "window": 63, "op": ">",
             "value_pct": 0}]},
        "evidence": {
            "basis": "academic",
            "sources": ["George & Hwang (2004)"],
            "finding": "Directly implements the 52-week-high anchoring "
                       "effect (LITERATURE.md §2): proximity to the "
                       "52-week high predicts continued outperformance, "
                       "distinct from trailing-return momentum. ADX and "
                       "the relative-strength floor are added trend/RS "
                       "confirmation on top of the core academic signal.",
            "caveat": "George & Hwang's sample is US equities 1963-2001 — "
                      "not independently confirmed in Indian data at "
                      "time of writing.",
        },
    },
    {
        "id": "distribution_watch",
        "name": "Distribution watch (bearish)",
        "group": "Bearish",
        "description": "Downtrend rallying into swing resistance — "
                       "short-side or exit-timing screen.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "trend", "direction": "down"},
            {"type": "near_resistance", "tolerance_pct": 2.5}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Mirror-image technical construction (downtrend + "
                       "resistance rejection); no dedicated academic "
                       "study reviewed for this document.",
            "caveat": "Bearish/short-side signals carry the same "
                      "unvalidated-pattern caveats as the long-side "
                      "practitioner presets above.",
        },
    },
    {
        "id": "sector_leader_pullback",
        "name": "Pullback in a leading sector",
        "group": "Relative strength",
        "description": "50 EMA support inside a sector that's among the "
                       "top 3 by 3-month equal-weight momentum — buying "
                       "strength, not hope.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "sector_rank", "window": 63, "top": 3},
            {"type": "support_at_ma", "ma": "ema_50",
             "tolerance_pct": 1.5, "lookback": 3}]},
        "evidence": {
            "basis": "mixed",
            "sources": ["Jegadeesh & Titman (1993)"],
            "finding": "Sector-level equal-weight momentum ranking is a "
                       "mechanical extension of the cross-sectional "
                       "momentum construction (LITERATURE.md §1) applied "
                       "to sector aggregates rather than individual "
                       "stocks; this specific extension is not "
                       "independently validated in the literature "
                       "reviewed.",
            "caveat": "Equal-weight sector construction is an "
                      "approximation — no free-float/cap-weighted sector "
                      "index data is available to this screener.",
        },
    },
    {
        "id": "rs_leader_near_high",
        "name": "RS leader near 52-week high",
        "group": "Relative strength",
        "description": "Top-quintile 3-month relative strength, still "
                       "within striking distance of new highs.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "rs_percentile", "window": 63, "basis": "return",
             "op": ">=", "value": 80},
            {"type": "range", "field": "pct_from_52w_high", "min": -5}]},
        "evidence": {
            "basis": "mixed",
            "sources": ["Jegadeesh & Titman (1993)", "George & Hwang (2004)"],
            "finding": "Combines a window-based relative-strength "
                       "percentile ranking — a practitioner variant of "
                       "the academic cross-sectional momentum "
                       "construction, using a raw window return rather "
                       "than the literature's 12-1 skip-month "
                       "construction (see momentum_12_1_leaders) — with "
                       "George-Hwang 52-week-high proximity "
                       "(LITERATURE.md §2).",
            "caveat": "The RS leg is not the exact academic construction; "
                      "treat as a practitioner variant grounded in, but "
                      "not identical to, family 1.",
        },
    },
    {
        "id": "lagging_sector_bounce",
        "name": "Bounce in a lagging sector (contrarian)",
        "group": "Bearish",
        "description": "Contrarian/mean-reversion only: a hammer reversal "
                       "in a sector among the bottom 3 by momentum. Not a "
                       "trend-following signal — the sector is weak by "
                       "construction; this is a bet on a short-term bounce.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "sector_rank", "window": 63, "bottom": 3},
            {"type": "candle", "pattern": "hammer", "lookback": 2}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Contrarian sector + candlestick combination; no "
                       "dedicated academic study reviewed for this "
                       "document.",
            "caveat": "Deliberately contrarian to the momentum evidence "
                      "in LITERATURE.md §1 — a bet that a specific "
                      "reversal pattern overrides sector-level momentum "
                      "persistence, which is the higher-evidence default.",
        },
    },
    {
        "id": "weekly_squeeze",
        "name": "Weekly uptrend, daily volatility squeeze",
        "group": "Breakouts",
        "description": "Higher-timeframe trend intact while the daily "
                       "chart coils into its tightest Bollinger bandwidth "
                       "in a year — a base building inside a bigger "
                       "uptrend, not a standalone squeeze.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "trend", "direction": "up", "timeframe": "weekly"},
            {"type": "bb_squeeze", "percentile": 20, "lookback": 252}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Multi-timeframe trend + volatility-contraction "
                       "combination; no dedicated academic study "
                       "reviewed for this document.",
            "caveat": "Same direction-agnostic-squeeze caveat as "
                      "nr7_squeeze.",
        },
    },
    {
        "id": "gap_up_followthrough",
        "name": "Gap-up with volume follow-through",
        "group": "Breakouts",
        "description": "A recent gap-up (open ≥2% above the prior close) "
                       "confirmed by expanded volume and an intact "
                       "uptrend — the gap wasn't a one-day wonder.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "gap", "direction": "up", "min_gap_pct": 2.0,
             "lookback": 5},
            {"type": "volume_spike", "min_ratio": 1.5},
            {"type": "trend", "direction": "up"}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Gap-and-go continuation pattern; no dedicated "
                       "academic study reviewed for this document.",
            "caveat": "Not to be confused with post-earnings-announcement "
                      "drift (an academic effect) — this screener has no "
                      "earnings-date data and cannot distinguish an "
                      "earnings gap from any other gap.",
        },
    },
    {
        "id": "accumulation_delivery",
        "name": "Accumulation: volume spike + high delivery",
        "group": "Breakouts",
        "description": "A volume spike where a high share of that "
                       "volume settled as delivery rather than "
                       "same-day intraday/leveraged trading — the "
                       "practitioner reading of high delivery % as a "
                       "proxy for genuine buying.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "volume_spike", "min_ratio": 1.5},
            {"type": "compare", "left": "delivery_pct", "op": ">=",
             "right": 60}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Delivery % above ~60% alongside a volume spike "
                       "is a widely used Indian retail/practitioner "
                       "heuristic for distinguishing accumulation from "
                       "intraday churn; no dedicated academic study "
                       "reviewed for this document.",
            "caveat": "Delivery % comes from NSE's bhavcopy and only "
                      "exists from the 2026-07-20 side-by-side restart "
                      "onward — this preset legitimately matches "
                      "nothing on older as-of dates or on universes "
                      "bhavcopy-update hasn't been run against.",
        },
    },

    # ------------------------------------------------------ v0.9 additions
    # ROADMAP Item 9 — see LITERATURE.md for the full review each of these
    # points back to.
    {
        "id": "momentum_12_1_leaders",
        "name": "12-1 momentum leaders",
        "group": "Relative strength",
        "description": "Top-quintile 12-month momentum, most recent "
                       "month excluded (the academic skip-month "
                       "construction), with an extra liquidity floor so "
                       "the ranking isn't led by thinly traded names.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "rs_percentile", "basis": "mom_12_1", "op": ">=",
             "value": 80},
            {"type": "range", "field": "turnover_cr", "min": 5}]},
        "evidence": {
            "basis": "academic",
            "sources": ["Jegadeesh & Titman (1993)", "Jegadeesh (1990)",
                       "Sehgal & Balakrishnan (2002)"],
            "finding": "Directly implements cross-sectional momentum's "
                       "canonical 12-1 skip-month construction "
                       "(LITERATURE.md §1), replicated in Indian equities "
                       "by Sehgal & Balakrishnan (2002).",
            "caveat": "Momentum crashes (Daniel & Moskowitz 2016) — this "
                      "screener is long-only with no volatility scaling "
                      "or crash-mitigation overlay. A 2026-08-31 "
                      "pre-registered backtest comparing this preset "
                      "against continuous_momentum's information-"
                      "discreteness filter found this plain gate's "
                      "20-bar excess net matched or beat the filtered "
                      "version on both universes — see "
                      "continuous_momentum's own evidence for the full "
                      "numbers.",
        },
    },
    {
        "id": "continuous_momentum",
        "name": "Continuous momentum (information discreteness)",
        "group": "Relative strength",
        "description": "Same top-quintile 12-1 momentum gate as above, "
                       "further filtered to momentum built from many "
                       "small, steady positive-return days rather than "
                       "a few large jumps — the 'frog in the pan' "
                       "continuous case that persists, vs. the discrete "
                       "case that fades.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "rs_percentile", "basis": "mom_12_1", "op": ">=",
             "value": 80},
            {"type": "compare", "left": "info_discreteness", "op": "<=",
             "right": -0.05}]},
        "evidence": {
            "basis": "academic",
            "sources": ["Da, Gurun & Warachka (2014)",
                       "Goyal, Jegadeesh & Subrahmanyam (2024)",
                       "Beckmeyer & Wiedemann (2025)"],
            "finding": "Information discreteness is the one momentum-"
                       "quality proxy that survives every control in "
                       "Da et al.'s Table 6 Panel B, independently "
                       "replicated internationally (Goyal-Jegadeesh-"
                       "Subrahmanyam 2024) and in Beckmeyer & "
                       "Wiedemann's own CMM paper — a rare case of one "
                       "signal holding up across three independent "
                       "sources. The -0.05 threshold is Da et al.'s "
                       "favourable-tail sign convention, pre-registered "
                       "here, not tuned on this codebase's own data.",
            "caveat": "US/international evidence, value-weighted "
                      "ex-microcap; Indian effect size unestablished — "
                      "that is what the cohorts are for. A reviewed and "
                      "declined alternative (CMM, the same paper's own "
                      "learned composite) needs 153 accounting+market "
                      "characteristics this codebase doesn't have, and "
                      "the paper's own Table 15 ablation shows a "
                      "returns-only replication underperforms plain "
                      "momentum — see LITERATURE.md for the full review. "
                      "Pre-registered backtest hypothesis (2026-08-31, "
                      "'continuous_momentum beats momentum_12_1_leaders "
                      "on 20-bar mean excess net') was REJECTED on both "
                      "universes: nifty500 -0.14% vs. +0.41% (baseline "
                      "wins), nse_full +0.24% vs. +0.25% (essentially "
                      "tied). The rs_percentile>=80 threshold's own "
                      "sensitivity grid flagged it as curve-fit-prone on "
                      "nifty500. Stated plainly, not spun: the academic "
                      "basis for information discreteness is real, but "
                      "the in-sample event-study evidence for THIS "
                      "preset does not (yet) support it over the plain "
                      "momentum gate — the forward cohort tracker is "
                      "the actual test.",
        },
    },
    {
        "id": "near_52w_high_ghw",
        "name": "52-week-high anchoring (GHW)",
        "group": "Relative strength",
        "description": "Close within 5% of the 52-week high with a "
                       "relative-strength floor — the George-Hwang "
                       "signal in its more direct form (no ADX filter).",
        "spec": {"logic": "AND", "conditions": [
            {"type": "range", "field": "pct_from_52w_high", "min": -5},
            {"type": "rs_percentile", "window": 63, "basis": "return",
             "op": ">=", "value": 60}]},
        "evidence": {
            "basis": "academic",
            "sources": ["George & Hwang (2004)"],
            "finding": "52-week-high proximity predicts continued "
                       "outperformance, and does so distinctly from "
                       "trailing-return momentum (LITERATURE.md §2).",
            "caveat": "Not independently confirmed in Indian data at "
                      "time of writing; developed-market sample "
                      "(1963-2001).",
        },
    },
    {
        "id": "tsmom_regime",
        "name": "Time-series momentum regime",
        "group": "Trend continuation",
        "description": "Price above its 200-day average with a positive "
                       "12-month return — the raw time-series momentum "
                       "signal, not a pullback-entry variant.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "compare", "left": "close", "op": ">",
             "right": "sma_200"},
            {"type": "range", "field": "roc_252", "min": 0}]},
        "evidence": {
            "basis": "academic",
            "sources": ["Moskowitz, Ooi & Pedersen (2012)", "Faber (2007)"],
            "finding": "Direct implementation: positive trailing "
                       "12-month return, confirmed by price above a "
                       "long moving average (Faber's practitioner "
                       "long-form of the same effect — LITERATURE.md §3).",
            "caveat": "Slow to react by construction (200-day filter); "
                      "whipsaw risk in choppy, range-bound markets.",
        },
    },
    {
        "id": "ma_timing_highvol",
        "name": "MA-timing in high-volatility names",
        "group": "Trend continuation",
        "description": "Uptrend filter restricted to the top-volatility "
                       "tercile of the universe, where moving-average "
                       "timing rules were found most profitable.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "trend", "direction": "up"},
            {"type": "atr_pct_percentile", "op": ">=", "value": 70}]},
        "evidence": {
            "basis": "mixed",
            "sources": ["Brock, Lakonishok & LeBaron (1992)",
                       "Han, Yang & Zhou (2013)",
                       "Sullivan, Timmermann & White (1999)"],
            "finding": "Han, Yang & Zhou found MA-rule profitability "
                       "concentrated in high-idiosyncratic-volatility "
                       "stocks (LITERATURE.md §4) — this screen applies "
                       "the existing trend filter only to that subset.",
            "caveat": "The Sullivan-Timmermann-White data-snooping "
                      "critique of MA rules generally still applies; "
                      "high-volatility names also carry higher drawdown "
                      "risk mechanically.",
        },
    },
    {
        "id": "volume_momentum",
        "name": "Volume-confirmed momentum",
        "group": "Relative strength",
        "description": "Strong relative strength with a rising volume "
                       "ratio — the 'attention-confirmed' half of the "
                       "Lee-Swaminathan volume/momentum interaction.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "rs_percentile", "window": 63, "basis": "return",
             "op": ">=", "value": 70},
            {"type": "volume_spike", "min_ratio": 1.3}]},
        "evidence": {
            "basis": "academic",
            "sources": ["Lee & Swaminathan (2000)"],
            "finding": "Volume predicts momentum duration and magnitude; "
                       "this implements the simpler, more conservative "
                       "'attention-confirmed continuation' slice of the "
                       "paper's volume/momentum interaction matrix "
                       "(LITERATURE.md §5), not the full "
                       "high-volume-winner/low-volume-loser matrix.",
            "caveat": "Volume is a moderating signal in the original "
                      "study, not a stand-alone one — this preset "
                      "requires both legs, consistent with that.",
        },
    },
    {
        "id": "lowvol_defensive",
        "name": "Low-volatility defensive",
        "group": "Reversals",
        "description": "Bottom-tercile realized volatility with an "
                       "intact long-term trend — a defensive bucket, not "
                       "a momentum bet.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "atr_pct_percentile", "op": "<=", "value": 30},
            {"type": "compare", "left": "close", "op": ">",
             "right": "sma_200"}]},
        "evidence": {
            "basis": "academic",
            "sources": ["Blitz & van Vliet (2007)",
                       "Ang, Hodrick, Xing & Zhang (2006)"],
            "finding": "Low-volatility stocks earn superior "
                       "risk-adjusted returns — the 'volatility puzzle' "
                       "(LITERATURE.md §6). The trend filter avoids "
                       "surfacing low-volatility names that are simply "
                       "in a slow bleed.",
            "caveat": "Can lag badly in strong bull-market momentum "
                      "regimes by construction; not independently "
                      "confirmed in Indian data in this review.",
        },
    },
    {
        "id": "minervini_stage2",
        "name": "Minervini stage 2 template",
        "group": "Trend continuation",
        "description": "The full practitioner trend template: price "
                       "stacked above rising 50/150/200-day averages, "
                       "well clear of the 52-week low, within range of "
                       "the 52-week high, with a relative-strength floor.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "compare", "left": "close", "op": ">",
             "right": "sma_50"},
            {"type": "compare", "left": "sma_50", "op": ">",
             "right": "sma_150"},
            {"type": "compare", "left": "sma_150", "op": ">",
             "right": "sma_200"},
            {"type": "compare", "left": "sma_200_slope", "op": ">",
             "right": 0},
            {"type": "range", "field": "pct_from_52w_low", "min": 30},
            {"type": "range", "field": "pct_from_52w_high", "min": -25},
            {"type": "rs_percentile", "window": 63, "basis": "return",
             "op": ">=", "value": 70}]},
        "evidence": {
            "basis": "practitioner",
            "sources": [],
            "finding": "Full Minervini/O'Neil 'stage 2' trend template "
                       "(LITERATURE.md §7) — explicitly practitioner, "
                       "weak academic support, real survivorship-bias "
                       "risk in its supporting case-study folklore.",
            "caveat": "'sma_200 rising' reuses this codebase's existing "
                      "5-bar-slope convention (same as the `trend` "
                      "condition's EMA50 slope check), which is shorter "
                      "than the ~1-month rise Minervini's template "
                      "specifies — a documented approximation, not the "
                      "literal original rule. No peer-reviewed "
                      "out-of-sample test of this exact multi-part "
                      "conjunction is known to the author of "
                      "LITERATURE.md.",
        },
    },
    {
        "id": "vcp_breakout",
        "name": "VCP breakout (Minervini)",
        "group": "Trend continuation",
        "description": "Minervini's stage-2 trend template plus a "
                       "genuine Volatility Contraction Pattern — "
                       "progressively smaller pullback legs still "
                       "basing near the top — breaking out on volume.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "compare", "left": "close", "op": ">",
             "right": "sma_50"},
            {"type": "compare", "left": "sma_50", "op": ">",
             "right": "sma_150"},
            {"type": "compare", "left": "sma_150", "op": ">",
             "right": "sma_200"},
            {"type": "compare", "left": "sma_200_slope", "op": ">",
             "right": 0},
            {"type": "rs_percentile", "window": 63, "basis": "return",
             "op": ">=", "value": 70},
            {"type": "vcp", "min_contractions": 2, "lookback": 130},
            {"type": "breakout_resistance", "lookback": 5},
            {"type": "volume_spike", "min_ratio": 1.5}]},
        "evidence": {
            "basis": "practitioner",
            "sources": ["Minervini, M. (2013). Trade Like a Stock "
                       "Market Wizard. McGraw-Hill."],
            "finding": "Minervini's Volatility Contraction Pattern "
                       "(LITERATURE.md §8) — the trend-template context "
                       "plus the actual multi-leg contraction pattern "
                       "LITERATURE.md's family #7 only name-dropped "
                       "until now, breaking out on the final "
                       "contraction's high with expanded volume, the "
                       "book's own trigger rule.",
            "caveat": "No controlled backtest of this exact conjunction "
                      "is known to the author of LITERATURE.md — "
                      "practitioner, unvalidated, same evidentiary "
                      "standing as `minervini_stage2` above. The "
                      "`vcp` condition's own depth/basing construction "
                      "is this codebase's interpretation of the book's "
                      "description, not a formula the book states "
                      "numerically.",
        },
    },

    # ----------------------------------------------------- v0.17 additions
    # ROADMAP Item 19 — Marcel Link, *High Probability Trading* (2003).
    # See LITERATURE.md §10 for the full review each of these points back
    # to. All five are `basis: practitioner` — none earns anything until
    # it survives the same backtest + cohort gauntlet as the rest.
    {
        "id": "link_high_probability_pullback",
        "name": "Link high-probability pullback (Ch. 10 composite)",
        "group": "Trend continuation",
        "description": "Weekly uptrend with a daily pullback to the 50 "
                       "EMA, RSI neither collapsed nor overbought, and "
                       "ADX above Link's own strong-trend line (30, "
                       "stricter than this screener's canonical 25).",
        "spec": {"logic": "AND", "conditions": [
            {"type": "trend", "direction": "up", "timeframe": "weekly"},
            {"type": "support_at_ma", "ma": "ema_50",
             "tolerance_pct": 1.5, "lookback": 3},
            {"type": "range", "field": "rsi", "min": 35, "max": 55},
            {"type": "range", "field": "adx", "min": 30}]},
        "evidence": {
            "basis": "practitioner",
            "sources": ["Link, M. (2003). High Probability Trading."],
            "finding": "Direct implementation of the book's Chapter 10 "
                       "flagship composite setup — Link's own claim, "
                       "not an independently replicated academic "
                       "result. See LITERATURE.md §10.",
            "caveat": "Composite of individually-plausible rules; the "
                      "composite itself is untested folklore until "
                      "this screener's own backtest/cohort numbers "
                      "land. The ADX-30 threshold is Link's own "
                      "convention, not this codebase's canonical "
                      "ADX-25 'strong trend' bar used elsewhere.",
        },
    },
    {
        "id": "link_oscillator_timed_entry",
        "name": "Link oscillator-timed entry",
        "group": "Trend continuation",
        "description": "Uptrend with RSI turning up through 40 — the "
                       "oversold reset caught on the turn, not while "
                       "still falling — and ADX confirming a strong "
                       "trend.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "trend", "direction": "up"},
            {"type": "threshold_cross", "field": "rsi", "level": 40,
             "direction": "above", "lookback": 3},
            {"type": "range", "field": "adx", "min": 30}]},
        "evidence": {
            "basis": "practitioner",
            "sources": ["Link, M. (2003). High Probability Trading."],
            "finding": "Chapter 7's 'buy the oversold reset in an "
                       "uptrend, on the turn, never into it' entry "
                       "timing rule — see LITERATURE.md §10.",
            "caveat": "No dedicated academic study of RSI-threshold-"
                      "cross entry timing reviewed for this document.",
        },
    },
    {
        "id": "link_trend_breakout",
        "name": "Link trend breakout",
        "group": "Breakouts",
        "description": "A tight-range breakout above resistance on "
                       "expanded volume, filtered to only fire with "
                       "the higher (weekly) timeframe already trending "
                       "up — breakouts in the direction of the major "
                       "trend work best.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "tight_range", "bars": 10, "max_range_pct": 8},
            {"type": "breakout_resistance", "lookback": 5},
            {"type": "volume_spike", "min_ratio": 1.5},
            {"type": "trend", "direction": "up", "timeframe": "weekly"}]},
        "evidence": {
            "basis": "practitioner",
            "sources": ["Link, M. (2003). High Probability Trading."],
            "finding": "Chapter 8 refinement of a standard "
                       "breakout-on-volume construction (already used "
                       "by this screener's breakout_volume preset), "
                       "adding a higher-timeframe trend filter — see "
                       "LITERATURE.md §10.",
            "caveat": "Same unvalidated-breakout-construction caveat "
                      "as breakout_volume; the added weekly-trend "
                      "filter narrows the screen further without "
                      "independent confirmation of the combination's "
                      "edge.",
        },
    },
    {
        "id": "squeeze_release",
        "name": "Squeeze release",
        "group": "Breakouts",
        "description": "A TTM Squeeze (Bollinger Bands inside the "
                       "Keltner Channel) that just fired, confirmed by "
                       "a volume spike, in the direction of the "
                       "existing uptrend.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "ttm_squeeze", "state": "fired"},
            {"type": "volume_spike", "min_ratio": 1.5},
            {"type": "trend", "direction": "up"}]},
        "evidence": {
            "basis": "practitioner",
            "sources": ["Carter, J. (2005). Mastering the Trade. "
                       "McGraw-Hill."],
            "finding": "John Carter's TTM Squeeze (LITERATURE.md §8): "
                       "low volatility (Bollinger Bands inside the "
                       "Keltner Channel) tends to precede a volatility "
                       "expansion; this preset fires on the release, "
                       "not just the squeeze itself.",
            "caveat": "Carter's own rule pairs the fire with his "
                      "momentum-histogram color, which this codebase "
                      "does not implement — `volume_spike` substitutes "
                      "as directional confirmation, a stated deviation "
                      "from the original rule, not the literal "
                      "construction. No controlled backtest of this "
                      "exact conjunction is known to the author of "
                      "LITERATURE.md.",
        },
    },
    {
        "id": "link_persistent_strength",
        "name": "Link persistent strength",
        "group": "Trend continuation",
        "description": "RSI pinned at or above 60 for 15 straight bars "
                       "while the trend holds — a pinned-high "
                       "oscillator read as trend confirmation, "
                       "deliberately the opposite of the naive "
                       "'overbought means sell' read.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "persistence", "field": "rsi", "op": ">=",
             "value": 60, "bars": 15},
            {"type": "trend", "direction": "up"}]},
        "evidence": {
            "basis": "practitioner",
            "sources": ["Link, M. (2003). High Probability Trading."],
            "finding": "Chapter 7: an oscillator pinned at an extreme "
                       "for an extended period signals a strong trend, "
                       "not an imminent reversal — see LITERATURE.md "
                       "§10.",
            "caveat": "Directly contrarian to a naive 'RSI overbought' "
                      "reading; no dedicated academic study of this "
                      "exact persistence construction reviewed for "
                      "this document.",
        },
    },
    {
        "id": "link_bullish_divergence",
        "name": "Link bullish divergence",
        "group": "Reversals",
        "description": "Price makes a lower low at horizontal support "
                       "while RSI makes a higher low — momentum fading "
                       "on the down move. The reversal setup with the "
                       "weakest evidence basis of this book's screens.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "divergence", "kind": "bullish", "oscillator": "rsi",
             "lookback": 40},
            {"type": "near_support", "tolerance_pct": 3.0}]},
        "evidence": {
            "basis": "practitioner",
            "sources": ["Link, M. (2003). High Probability Trading."],
            "finding": "Classic bullish price/oscillator divergence at "
                       "a support level — see LITERATURE.md §10.",
            "caveat": "Divergence has the weakest evidence basis of "
                      "the five Link presets in this codebase: "
                      "pivot-based divergence detection is itself a "
                      "discretionary, much-disputed construction with "
                      "no academic backing reviewed here, on top of "
                      "the general practitioner caveats the other four "
                      "presets already carry.",
        },
    },

    # ------------------------------------------------------ cap-tier family
    # ROADMAP Item 26 — see LITERATURE.md §13. nifty500-only (cap_tier is
    # NaN elsewhere, see evaluator.cap_tier_data_gap_warning).
    {
        "id": "large_cap_quality_trend",
        "name": "Large-cap quality trend",
        "group": "Cap-tier specialized",
        "description": "Large-cap (Nifty 100) names in a confirmed "
                       "uptrend with calmer-than-typical volatility — "
                       "trend/quality over aggressive momentum, since "
                       "momentum itself is weakest among large caps.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "cap_tier", "in": ["large"]},
            {"type": "compare", "left": "close", "op": ">",
             "right": "sma_50"},
            {"type": "compare", "left": "sma_50", "op": ">",
             "right": "sma_200"},
            {"type": "atr_pct_percentile", "op": "<=", "value": 40}]},
        "evidence": {
            "basis": "academic",
            "sources": ["Banz (1981)", "Hong, Lim & Stein (2000)"],
            "finding": "Hong-Lim-Stein find momentum profitability "
                       "declines sharply with firm size and is weakest "
                       "among large, well-covered stocks (LITERATURE.md "
                       "§13) — this preset leans into trend confirmation "
                       "and lower volatility instead of a momentum gate, "
                       "matching where the evidence says large caps "
                       "actually behave differently from smaller ones.",
            "caveat": "This is a trend/quality construction, not a "
                      "backtested large-cap-specific strategy — the "
                      "sma_50>sma_200 + low-ATR%-percentile combination "
                      "is not itself independently evidenced, only the "
                      "size-momentum relationship motivating the design "
                      "choice is. No India study was located combining "
                      "size and momentum together — see LITERATURE.md "
                      "§13 for that gap stated plainly.",
        },
    },
    {
        "id": "midcap_momentum_breakout",
        "name": "Mid-cap momentum breakout",
        "group": "Cap-tier specialized",
        "description": "Mid-cap (Nifty Midcap 150) names breaking out on "
                       "volume with a relative-strength floor — a middle "
                       "ground between the large-cap trend preset and "
                       "the small-cap momentum preset.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "cap_tier", "in": ["mid"]},
            {"type": "breakout_resistance", "lookback": 5, "buffer_pct": 0},
            {"type": "volume_spike", "min_ratio": 1.5},
            {"type": "rs_percentile", "window": 63, "basis": "return",
             "op": ">=", "value": 60}]},
        "evidence": {
            "basis": "academic",
            "sources": ["Banz (1981)", "Hong, Lim & Stein (2000)"],
            "finding": "Mid caps sit between the weak-momentum large-cap "
                       "end and the strong-momentum small-cap end of "
                       "Hong-Lim-Stein's size gradient (LITERATURE.md "
                       "§13) — a moderate momentum/breakout gate reflects "
                       "that middle position rather than either extreme.",
            "caveat": "No dedicated academic study of this exact "
                      "breakout+volume+RS combination on Indian mid-caps "
                      "specifically — the size-momentum gradient motivating "
                      "the design is US evidence; the India size-premium "
                      "studies cited in LITERATURE.md §13 don't isolate a "
                      "mid-cap tier the way NSE's own Nifty Midcap 150 does.",
        },
    },
    {
        "id": "smallcap_momentum_liquid",
        "name": "Small-cap momentum (liquidity-screened)",
        "group": "Cap-tier specialized",
        "description": "Small-cap (Nifty Smallcap 250) names with "
                       "top-quintile 12-1 momentum, gated by a stricter "
                       "liquidity floor than this preset family would "
                       "otherwise use — small-cap momentum is the "
                       "strongest of the three tiers but also the most "
                       "exposed to thin-trading risk.",
        "spec": {"logic": "AND", "conditions": [
            {"type": "cap_tier", "in": ["small"]},
            {"type": "rs_percentile", "basis": "mom_12_1", "op": ">=",
             "value": 80},
            {"type": "range", "field": "turnover_cr", "min": 10}]},
        "evidence": {
            "basis": "academic",
            "sources": ["Banz (1981)", "Hong, Lim & Stein (2000)",
                       "Sehgal & Tripathi (2005)", "Sobti (2018)",
                       "Vasishth & Sehgal (2021)"],
            "finding": "Hong-Lim-Stein find momentum profitability "
                       "strongest among smaller, low-analyst-coverage "
                       "stocks, asymmetrically so for past losers "
                       "(LITERATURE.md §13); Sehgal & Tripathi (2005) and "
                       "Sobti (2018) separately find a size premium in "
                       "Indian equities. The turnover_cr>=10 floor is "
                       "stricter than momentum_12_1_leaders' own >=5 — "
                       "small-cap thin-trading risk is real, not "
                       "hypothetical, same reasoning nse_full's own "
                       "stricter liquidity gate already documents.",
            "caveat": "Vasishth & Sehgal (2021) find the Indian size "
                      "premium sensitive to market-cap drift and not "
                      "uniformly persistent once universe membership "
                      "churns — stated plainly, not suppressed. No India "
                      "study was located combining size and momentum "
                      "together (LITERATURE.md §13); this preset's "
                      "specific construction is this project's own "
                      "synthesis of two separately evidenced effects, "
                      "not a replication of a joint study.",
        },
    },
]

# Which universes a preset is meaningful on (ROADMAP Item 15 follow-up).
# Computed from the spec, not hand-tagged per preset: a preset that uses
# a sector/sector_rank condition only makes sense on a universe that
# actually carries sector/industry data (today: nifty500 only — nse_full's
# raw NSE listing has none, see evaluator.sector_data_gap_warning). This
# way a newly-added preset is tagged correctly automatically instead of
# relying on someone remembering to set a field by hand. `cap_tier`
# follows the identical reasoning and restriction (nifty500-only — see
# evaluator.cap_tier_data_gap_warning), so both checks are folded into
# one generalized function rather than duplicated independently.
_SECTOR_ONLY_UNIVERSES = (universes.DEFAULT_UNIVERSE,)
_CAP_TIER_ONLY_UNIVERSES = (universes.DEFAULT_UNIVERSE,)


def _preset_universes(spec: dict) -> list[str]:
    types_used = {c.get("type") for c in spec.get("conditions", [])}
    uses_sector = bool(types_used & SECTOR_DEPENDENT_TYPES)
    uses_cap_tier = bool(types_used & CAP_TIER_DEPENDENT_TYPES)
    if uses_sector or uses_cap_tier:
        ids = _SECTOR_ONLY_UNIVERSES if uses_sector else _CAP_TIER_ONLY_UNIVERSES
    else:
        ids = tuple(universes.UNIVERSES)
    return list(ids)


# T1 evidence protocol (EVIDENCE_PROTOCOL.md) — required keys on a
# retirement_record, checked at import time same as everything else
# below, so a malformed archival record fails immediately rather than
# surfacing as a confusing None somewhere in the UI.
_RETIREMENT_RECORD_KEYS = ("date", "verdict", "n_cohorts", "days_elapsed",
                          "horizon", "mean_excess_net", "hit_rate")


def _validate_status(p: dict) -> None:
    status = p.setdefault("status", STATUS_ACTIVE)
    if status not in (STATUS_ACTIVE, STATUS_ARCHIVED):
        raise ValueError(
            f"{p['id']}: status must be one of "
            f"{(STATUS_ACTIVE, STATUS_ARCHIVED)}, got {status!r}")
    if status == STATUS_ARCHIVED:
        record = p.get("retirement_record")
        if not isinstance(record, dict):
            raise ValueError(
                f"{p['id']}: status=archived requires a "
                f"retirement_record dict (the T1 protocol's "
                f"\"record attached\" requirement)")
        missing = [k for k in _RETIREMENT_RECORD_KEYS if k not in record]
        if missing:
            raise ValueError(
                f"{p['id']}: retirement_record missing keys {missing}")


# fail fast: an invalid preset is a bug, not a runtime condition
_BY_ID = {}
for _p in PRESETS:
    dsl.validate(_p["spec"])
    _p["universes"] = _preset_universes(_p["spec"])
    _validate_status(_p)
    _BY_ID[_p["id"]] = _p


def active_presets() -> list[dict]:
    """`PRESETS` minus any archived by the T1 evidence protocol — the
    view every normal listing surface (CLI `presets`, the webapp
    dropdown) should use by default. Archived presets stay reachable
    by id via `get()` so an old saved dashboard selection or a direct
    link doesn't silently 404 — they're just excluded from discovery."""
    return [p for p in PRESETS if p.get("status") != STATUS_ARCHIVED]


def get(preset_id: str) -> dict:
    if preset_id not in _BY_ID:
        raise KeyError(
            f"unknown preset '{preset_id}'; available: "
            + ", ".join(sorted(_BY_ID)))
    return _BY_ID[preset_id]
