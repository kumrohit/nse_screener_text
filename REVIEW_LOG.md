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
