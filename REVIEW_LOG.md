# Weekly scorecard review log

Append-only, one dated entry per review, per EVIDENCE_PROTOCOL.md §4
(signed 2026-07-25). A plain human-readable file rather than JSONL —
this is a human ritual, not a machine-replayed one. Each entry: what
was read, the verdicts found, anything surprising.

---

## 2026-07-25 — first review (post sign-off)

Read immediately after signing EVIDENCE_PROTOCOL.md, per ROADMAP
SEQUENCING's "sign-then-read" instruction — the rules were locked
*before* this read, not fitted to what it would show.

**Method:** every `status: active` preset (12 total) against every
forward cohort on both `nifty500` and `nse_full`, via
`cohorts.scorecard()`'s `retirement` block (asymmetric verdict, signed
today — see §2). 9 (preset, universe) combinations currently have at
least one forward cohort; the rest have none yet.

**Result: all 9 read `insufficient_evidence`. Nothing eligible for a
real verdict yet.** Every preset with a forward cohort has exactly 1
(nifty500) entered 2026-07-13, ~12 days elapsed — nowhere near the
signed floor of ≥6 cohorts AND ≥90 days. This is the expected state
EVIDENCE_PROTOCOL.md §4 itself names ("this is the expected state for
most presets for most of the first ~3 months, not a problem to fix"),
not a surprise.

**One thing worth naming, not a bug:** `cohort list` shows several
older entries (2026-01-12, 2026-03-04, 2026-04-13) sharing the same
spec text as the 2026-07-13 forward cohorts. These are `mode: replay`
(in-sample, walled off from the OOS scorecard by design since ROADMAP
Item 17) or `completed` — correctly excluded from eligibility, not a
spec_hash mismatch. Confirmed by cross-checking the raw
`data/nifty500/cohorts.jsonl` spec_hash/mode/status fields directly
before writing this entry, rather than assuming the low `n_cohorts`
count was a bug in today's new verdict code.

**No action taken** — no preset touched, no archival steps applied.
Next review: ~2026-08-01 (weekly, per §4).

---

## 2026-08-28 — catch-up review (four weeklies missed)

**Cadence lapse, named plainly:** no session touched this repo between
2026-07-27 and 2026-08-28 — nothing ran the nightly `update`/`verify`/
`backup` cron either (see v0.20.3 and the Item 22 §A state-audit
commits earlier today for the full account, including a real
data-integrity bug found along the way). This is one catch-up entry
for the whole gap, not four backdated weeklies — EVIDENCE_PROTOCOL.md
§4 point 4 says note what's surprising, and there is nothing to note
for four weeks that had no session to review.

**Method:** same as 07-25 — every `status: active` preset (31 total,
up from 12 on 07-25) against every forward cohort on both `nifty500`
and `nse_full`, via `cohorts.scorecard()`'s `retirement` block. Same
9 (preset, universe) combinations have a forward cohort as on 07-25 —
**no new forward cohorts were created in the gap**, consistent with
nothing having run.

**Result: all 9 still read `insufficient_evidence`.** Elapsed time is
now 46/90 days (up from 12/90); cohort count is unchanged (1/6 for
four combos, 3/6 for `flat_base_52w`/nifty500). Nowhere near the
signed floor — expected, not a surprise.

| preset | universe | n cohorts | 20-bar OOS mean excess (net) | 20-bar hit rate | verdict |
|---|---|---|---|---|---|
| support_50ema_uptrend | nifty500 | 1 | +0.11% | 100% | insufficient_evidence |
| support_50ema_uptrend | nse_full | 1 | +1.50% | 100% | insufficient_evidence |
| momentum_12_1_leaders | nifty500 | 1 | +1.07% | 100% | insufficient_evidence |
| momentum_12_1_leaders | nse_full | 1 | +1.36% | 100% | insufficient_evidence |
| minervini_stage2 | nifty500 | 1 | +0.70% | 100% | insufficient_evidence |
| minervini_stage2 | nse_full | 1 | +0.55% | 100% | insufficient_evidence |
| flat_base_52w | nifty500 | 3 | +0.48% | 33% | insufficient_evidence |
| flat_base_52w | nse_full | 1 | +0.01% | 100% | insufficient_evidence |
| support_20ema_strong_trend | nifty500 | 1 | -0.20% | 0% | insufficient_evidence |

20-bar numbers are **observed, not actionable** at this sample size —
per protocol, reported for the record, not for a decision. No `watch`
or `retire` verdict fired anywhere.

**One thing worth naming, not a bug:** 8 of the 9 combos show a
*positive* 20-bar OOS mean excess (the exception,
`support_20ema_strong_trend`, is also the only combo with just 39
tracked names). Every forward cohort here shares the same entry date,
2026-07-13 — these are 9 different filters applied to one market
snapshot, not 9 independent trials, so a shared sign across most of
them is far more likely a regime effect over this specific 46-day
window than 9 separate filter-specific edges appearing at once.
Flagged so a future reader doesn't over-read a pattern that thin,
shared-entry-date data can't actually support.

**No action taken** — no preset touched, no archival steps applied.
Next review: weekly from here, per §4 (cadence resuming with this
entry).

**Signed — Rohit, 2026-12-06.** Read and confirmed: all 9 combinations
correctly insufficient_evidence, no archival action required, the
regime-effect caveat above noted and accepted as-is.
