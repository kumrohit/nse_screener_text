# Evidence protocol — the lifecycle of a filter

**Status: SIGNED 2026-07-25.** All four sections below carry Rohit's
explicit sign-off (see §Sign-off). Sections marked **[LOCKED]** restate
a rule already decided in ROADMAP.md's T1 entry, decided *before* any
preset's numbers existed, on purpose — a retirement bar chosen after
looking at results is not a retirement bar, it's a rationalization.
Sections marked **[PROPOSAL, SIGNED]** were this document's own
suggestion, now confirmed rather than improvised under the pressure of
a number that just came in. Signing happened *before* the first
scorecard read of this protocol's lifetime (ROADMAP SEQUENCING,
2026-07-25 — "reading before signing converts every [LOCKED] label to
fiction") — see REVIEW_LOG.md for that first read.

**Scope.** This protocol governs single-symbol DSL presets tracked via
`cohorts.scorecard()` (ROADMAP Items 16/17). ROADMAP Item 21's pairs
discovery engine (`screener/pairs.py`) has its own separate evidence
surface — formation stats, a convergence diagnostic, a live z-score
screen — and is **not** wired into `cohorts.py`'s forward-cohort
tracking at all, so nothing in this document currently applies to it.
A pairs-specific evidence lifecycle, if one turns out to be needed, is
future scope for whenever pairs has enough live signal history to make
the question real.

## Why this exists

This screener now runs forward cohorts on real signals in real time
(ROADMAP Item 16/17). Once a filter has out-of-sample numbers attached
to it, three questions become unavoidable and need answers decided in
advance, not improvised under the pressure of a number that just came in:
when do you stop trusting a filter that's underperforming, when do you
start trusting one enough to act on it for real, and how often do you
actually look. This document is the answer to all three, written down
before the pressure exists.

## 1. Pre-registration [LOCKED, process — not code-enforced today]

A hypothesis must be stated *before* running a backtest, not fitted to
its result afterward. The mechanism already exists —
`backtest --hypothesis "..."` / `backtest_spec(hypothesis=...)` — logs
the stated expectation alongside the backtest's own numbers
(`data/backtest_log.jsonl`), so a hypothesis and its outcome are tied
together in the permanent record rather than one being quietly
forgotten if it turns out wrong.

**Today this is a discipline, not a gate**: `--hypothesis` is optional,
not required — nothing currently stops a backtest from running without
one. Treat "did I write the hypothesis down first" as a personal check
before every backtest, the same way pre-registration works in any other
empirical discipline. **[PROPOSAL]**: if this discipline turns out hard
to keep informally, `backtest_spec()` could require `hypothesis` for any
run whose output feeds a `cohort create`, i.e. enforced exactly at the
point a backtest is about to become a live-tracked commitment — not
enforced on exploratory/throwaway backtests, which would just encourage
inventing a hypothesis to satisfy the gate rather than to mean it.

## 2. Retirement rule [LOCKED, skew amendment SIGNED 2026-07-25]

A preset with **≥6 forward cohorts AND ≥90 days** since the earliest
one's `entry_date` gets a verdict at the **20-bar horizon**, asymmetric
rather than a single OR condition:

- **OOS mean excess net < 0 → retire.** A negative mean is the real
  failure signal — the preset is actually losing money relative to
  baseline — and retires outright regardless of hit rate.
- **Mean excess net ≥ 0 but hit rate < 45% → watch, not retire.** A
  lone low hit rate with non-negative mean excess describes a few big
  winners carrying many small losers — a shape mismatch with whatever
  mental model produced the preset, not a demonstrated performance
  failure. Worth a closer look during the weekly review (§4), not an
  automatic tombstone.
- Otherwise → **retain**.

**Why the amendment, not the original symmetric OR rule:** the original
text ("mean < 0 OR hit rate < 45% → retire") would tombstone a preset
that's net profitable purely because its winners are few and large —
exactly the payoff shape a trend-following or breakout-style filter is
*supposed* to have. Retiring on hit rate alone, with money still being
made, would selection-bias this system's surviving preset library
toward high-hit-rate/small-edge filters and away from legitimate
low-hit-rate/big-edge ones, for reasons that have nothing to do with
whether either kind actually works. "Watch" preserves the review
discipline (a low hit rate is still flagged, still looked at every
week) without forcing an archival decision the underlying evidence
doesn't support.

**The 20-bar horizon is this implementation's own judgment call, not
specified in the locked ROADMAP text — flagged here for sign-off, not
silently assumed.** 20 bars matches `backtest.py`'s own
`SENSITIVITY_HORIZON` convention as "the" reference horizon elsewhere in
this codebase (the sensitivity grid, the cache-hit-vs-cold-build perf
test) — reused here for consistency, not because 20 bars is uniquely
correct. Alternatives considered and rejected for now: the 5-bar horizon
reacts to noise too fast for a retirement decision; the 60-bar horizon
takes nearly a quarter to accumulate 6 cohorts' worth of completed
milestones, which fights the 90-day timeline this same rule sets.
**If you'd rather retire on a different horizon, or require agreement
across more than one, say so and this changes — it's a one-line
constant (`cohorts.RETIREMENT_HORIZON`).**

**Mechanism.** `cohorts.scorecard(universe_id, spec_hash, ...)`'s
return dict carries a `retirement` block computed automatically on
every call — never a separate step to remember:
```
{"eligible": bool,           # >=6 cohorts and >=90 days met?
 "verdict": "retain" | "watch" | "retire" | "insufficient_evidence",
 "n_cohorts": int, "days_elapsed": int | None,
 "min_cohorts": 6, "min_days": 90, "horizon": 20,
 "mean_excess_net": float | None, "hit_rate": float | None,
 "hit_rate_floor": 0.45}
```
Surfaced in the CLI (`scorecard` command, a `T1 retirement check` line)
and the web UI (cohorts → scorecard view, same line) — both already
print `verdict.upper()`/`verdict.toUpperCase()` generically, so "watch"
needed no display code change, only the verdict logic itself
(`cohorts._retirement_verdict`). **This is a diagnostic only — nothing
in this codebase archives a preset automatically.**
`screener/presets.py` is a Python source list, not a runtime store;
there is no code path that could silently retire something while
nobody's looking. A "watch" verdict requires no action beyond noting it
in the weekly review (§4) — it is not archived, has no
`retirement_record`, and a preset can move between "watch" and
"retain" freely from one week's numbers to the next as the OOS sample
grows. A "retire" verdict is read by a human during the weekly review
and acted on by hand:

1. Edit the preset's dict literal in `presets.py`: set
   `"status": presets.STATUS_ARCHIVED` and attach a `retirement_record`
   — required keys `date`, `verdict`, `n_cohorts`, `days_elapsed`,
   `horizon`, `mean_excess_net`, `hit_rate` (copy straight from the
   `retirement` block above). Validated at import time — a malformed
   record fails the whole test suite immediately, the same fail-fast
   posture as an invalid DSL spec.
2. Archived presets disappear from `presets.active_presets()` (the CLI
   `presets` list, the webapp dropdown) but stay reachable by id via
   `presets.get()` — an old saved dashboard selection or a direct link
   doesn't silently 404, it just stops showing up in discovery.
3. **The cohorts themselves are never touched.** Retiring a preset is
   not the same operation as `cohort delete` — the OOS track record
   that justified retirement stays exactly where it is, still counted
   by `scorecard()`, for exactly the same survivorship-guard reason the
   two-tier cohort deletion (ROADMAP v0.15.1/.2) exists: a retired
   filter's own losing record is the evidence, and quietly erasing it
   the moment it stops looking good would be the precise bias this
   whole tracking system was built to escape.

## 3. Promotion rule [PROPOSAL, SIGNED 2026-07-25 — as proposed, unchanged]

The ROADMAP's own T1 entry names this open: "what OOS evidence
qualifies a filter as an entry trigger for the full momentum system."
No default exists in this codebase to fall back on, and — importantly —
**this codebase has no execution layer to promote a filter *into***:
`allocate.py` sizes a hypothetical position, it does not place an order;
every backtest/cohort report carries a "not investment advice" posture
by design (TECHNICAL_DESIGN.md §1). Promotion is entirely about your own
separate trading process, not a code change here. Proposed bar, mirroring
the retirement rule's own shape and strictness rather than inventing a
looser one just because promotion feels like the more exciting decision:

- **≥6 forward cohorts AND ≥90 days** (same eligibility gate as
  retirement — no filter should be actionable on less evidence than the
  minimum needed to *even measure* it) — **AND**
- 20-bar OOS mean excess net > 0 **AND** hit rate ≥ 55% (a real margin
  above the 45% retirement floor, not just "technically not retired" —
  "not yet disproven" and "positively earned" should not be the same
  bar) — **AND**
- The IS (backtest) and OOS (cohort) numbers agree in sign at the same
  horizon (`scorecard()`'s `in_sample`/`horizons` blocks, side by side
  already) — a filter whose backtest and forward record disagree in
  direction has a diagnosis problem, not a promotion case.

**Open-limitations addition (signed alongside the bar above):** whenever
`promotion_verdict()` is eventually built, a "promote" result must carry
an explicit list of open limitations alongside the verdict — not a bare
`promote: true` with nothing attached. At minimum: any data-quality
flags (jump/thin-history/stale, `evaluator.py`'s existing per-match
flags) present on the filter's own matched symbols, the sample size
relative to the eligibility floor (barely-6-cohorts reads differently
than 40), and whether the OOS window covered more than one market
regime (a filter that's only ever been tested in a rising tape has a
real, nameable limitation, not a clean bill of health). This mirrors
the "flag it, don't silently assume" posture already used everywhere
else in this codebase (near-miss reporting, sector-data-gap warnings,
the survivorship caveat on every backtest) — a promotion verdict is a
real trading decision input, and an unconditional green light with no
attached caveats would be a worse failure mode than no promotion rule
at all.

None of this is enforced or even computed anywhere yet — no
`cohorts.promotion_verdict()` exists (unlike retirement, which is
wired into every `scorecard()` call). Deliberately not built until this
section is actually signed off, since shipping code for a policy that
might change on review is more churn than value. **Needs your read
before it's real, more than any other section here** — retirement only
risks over-trusting a filter for a few extra weeks before the rule
catches it; promotion risks acting on a filter that shouldn't be acted
on yet.

## 4. Weekly scorecard review ritual [PROPOSAL, SIGNED 2026-07-25 — weekly, as proposed]

No review cadence existed anywhere in this codebase's docs before this
one — first review already informally targeted for **~2026-07-25**
(ROADMAP SEQUENCING). Proposed ritual, intentionally lightweight (this
is a human process, not new automation — "small code support" per the
ROADMAP's own T1 scope was archival plumbing, not a scheduler):

1. For every preset with `status: active` and at least one forward
   cohort: `python -m screener.cli scorecard <preset_id>` (or the
   webapp's cohorts → scorecard view). Read the `T1 retirement check`
   line.
2. `verdict: retire` → apply §2's archival steps by hand. `verdict:
   watch` → no archival action, but note it (step 4) — a low hit rate
   worth keeping an eye on. `verdict: retain` → no action, evidence is
   holding. `verdict: insufficient_evidence` → no action, not enough
   data yet to judge either way — this is the expected state for most
   presets for most of the first ~3 months, not a problem to fix.
3. §3 is signed off (as proposed, no code yet): for every preset
   meeting the promotion bar by eye (`promotion_verdict()` doesn't
   exist yet, so this is a manual read of the same scorecard numbers
   against §3's criteria), flag it for your own separate review of
   whether to act on it — this codebase stops at the flag, deliberately
   (§3's own "no execution layer" point).
4. Note anything surprising (a verdict flipping since last week, a
   preset newly on watch, a preset suddenly eligible) in
   `REVIEW_LOG.md` — one dated entry per review, append-only, same
   spirit as the append-only logs elsewhere in this codebase
   (`screen_log.jsonl` etc.) but a plain human-readable file since this
   is a human ritual, not a machine-replayed one.

## Terminology note

"Archived" already has one existing, different meaning in this
codebase: a cohort that's reached its final (60-bar) milestone is
informally described as "archived" in TECHNICAL_DESIGN.md prose (its
formal name is `STATUS_COMPLETED`, not `STATUS_ARCHIVED`) — it stays
fully visible in every view and the scorecard, nothing about it is
hidden. This document's "archived preset" is a **different, formal**
status (`presets.STATUS_ARCHIVED`) meaning excluded from discovery. Say
"archived preset" or "completed cohort" explicitly rather than bare
"archived" when it matters which one you mean.

## Sign-off

Decided 2026-07-25, before the first scorecard read of this protocol's
lifetime (see REVIEW_LOG.md for that read).

- [x] §1 pre-registration discipline — **acknowledged as a personal
      check**; `--hypothesis` stays optional, no enforced gate at
      `cohort create` time
- [x] §2 retirement rule — the 90-day/6-cohort/45%-hit-rate numbers and
      the 20-bar horizon **as specified, with the asymmetric skew
      amendment**: mean excess < 0 retires outright; hit rate < 45%
      alone (mean ≥ 0) moves to "watch," not retirement
- [x] §3 promotion rule — **signed as proposed, unchanged**: ≥6
      cohorts/≥90 days AND 20-bar mean excess > 0 AND hit rate ≥ 55%
      AND IS/OOS sign agreement, plus the open-limitations addition
      above. Still uncoded by design — sign-off locks the criteria, not
      an implementation date
- [x] §4 review ritual — **weekly, as proposed**, logged to the new
      `REVIEW_LOG.md`
