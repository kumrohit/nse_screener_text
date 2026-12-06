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

---

## 2026-12-06 — second review (cadence lapsed again, named plainly)

The weekly cadence the 08-28 entry committed to resuming 2026-09-05
never started — this is only the third review ever, ~13 weeks after
the second. Named plainly, not glossed over, same as 08-28 did for
its own gap.

**Method:** identical to the prior two reviews — every `status:
active` preset against every forward cohort on both `nifty500` and
`nse_full`, via `cohorts.scorecard()`'s `retirement` block. Same 9
(preset, universe) combinations as 07-25 and 08-28 have a forward
cohort — **still no new forward cohorts created** since the 07-13
seeding batch; nothing has run `cohort create` in ~5 months.

**Result: all 9 still read `insufficient_evidence` — but now for a
different reason than before.** Elapsed time is 146/90 days,
comfortably past the signed floor. What's still short is the **cohort
count**: 1 cohort for four combos, 3 for `flat_base_52w`/nifty500 —
all far below the signed ≥6 floor. The retirement rule requires BOTH
≥6 cohorts AND ≥90 days; the time gate is now satisfied and will stay
satisfied forever, but the sample-size gate cannot close on its own —
it only moves if someone runs `cohort create` on these specs again.
Worth naming as its own finding: **this protocol cannot mature past
insufficient_evidence under the current operating pattern.**

**60-bar OOS numbers now exist for the first time** (the 60-bar
milestone, 07-13 + 60 trading bars, fell ~2026-10-06, unread until
today):

| preset | universe | n cohorts | 60-bar OOS mean excess (net) | 60-bar hit rate |
|---|---|---|---|---|
| support_50ema_uptrend | nifty500 | 1 | +3.18% | 100% |
| support_50ema_uptrend | nse_full | 1 | +5.20% | 100% |
| momentum_12_1_leaders | nifty500 | 1 | +4.14% | 100% |
| momentum_12_1_leaders | nse_full | 1 | +4.47% | 100% |
| minervini_stage2 | nifty500 | 1 | +5.75% | 100% |
| minervini_stage2 | nse_full | 1 | +6.74% | 100% |
| flat_base_52w | nifty500 | 3 | +1.70% | 100% |
| flat_base_52w | nse_full | 1 | -1.68% | 0% |
| support_20ema_strong_trend | nifty500 | 1 | -0.05% | 0% |

Still **observed, not actionable** — reported for the record per
protocol, not for a decision, since no combo clears the cohort-count
floor. No `watch` or `retire` verdict fired anywhere (every T1 line
reads `insufficient evidence (N/6 cohorts, 146/90 days)`).

**The pattern from 08-28 is now much stronger, not just repeated:** 7
of 9 combos show a *positive* 60-bar OOS excess, 6 of those 7 at a
100% hit rate. Read plainly: this is almost certainly the same
single-market-snapshot effect the 08-28 entry flagged at 20 bars, now
more pronounced at 60 — every forward cohort here still shares the
same 2026-07-13 entry date, so a 60-bar window spans the identical
~3-month market move for all nine. A near-uniform positive excess
with near-uniform 100% hit rates across unrelated filter logic (EMA
support, momentum, Minervini template, flat base) is the signature of
"the market went up broadly over this window," not nine independent
filter-specific edges appearing in lockstep. The two weakest combos —
`support_20ema_strong_trend` (nifty500, -0.05%/0%) and
`flat_base_52w`/nse_full (-1.68%/0%, down from +0.01%/100% at 20
bars) — are consistent with `support_20ema_strong_trend`'s
already-weakest standing at every prior horizon, and a reminder that
even within one shared regime, not every filter catches the same
tailwind.

**No action taken** — no preset touched, no archival steps applied;
the cohort-count gap (not an edge judgment) is the reason, and no
amount of reading the same 1-3 cohorts again will close it. Next
review: no fixed date committed this time, given the prior two
commitments both lapsed — resume when cohort creation resumes, or
whenever the next read happens, named honestly either way.

**DRAFT — pending Rohit confirmation.**
