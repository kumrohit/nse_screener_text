import { useQuery } from "@tanstack/react-query";
import { fetchScorecard, fetchScorecards, type Scorecard } from "../api/client";

import { Badge, Panel, Pct, Spinner } from "./ui";
import { Term } from "./Term";

const TONE: Record<string, "up" | "down" | "accent" | undefined> = { retain: "up", retire: "down", watch: "accent" };
const WORD: Record<string, string> = {
  retain: "retain", retire: "retire", watch: "watch", insufficient_evidence: "not enough evidence yet",
};
const p100 = (v: number | null | undefined) => (v == null ? null : 100 * v);

export function VerdictBadge({ s }: { s: Scorecard }) {
  return (
    <span className="inline-flex items-center gap-1">
      <Badge tone={TONE[s.verdict]}>{WORD[s.verdict] ?? s.verdict}</Badge>
      {s.promotion && <Badge tone="up">meets the promotion bar</Badge>}
    </span>
  );
}

/** One screen's verdict under the signed evidence protocol. */
export function VerdictPanel({ specHash }: { specHash: string }) {
  const q = useQuery({ queryKey: ["scorecard", specHash], queryFn: () => fetchScorecard(specHash) });
  if (q.isLoading) return <Panel title="Out-of-sample verdict"><div className="p-3"><Spinner /></div></Panel>;
  const s = q.data;
  if (!s) return null;
  return (
    <Panel title="Out-of-sample verdict" right={<VerdictBadge s={s} />}>
      <div className="grid grid-cols-2 gap-x-6 gap-y-1 p-3 text-[12px] sm:grid-cols-4">
        <div><div className="text-[11px] text-faint">Forward cohorts</div><div className="num">{s.n_forward} of 6</div></div>
        <div><div className="text-[11px] text-faint">Days of evidence</div><div className="num">{s.days_elapsed ?? 0} of 90</div></div>
        <div><div className="text-[11px] text-faint">20-bar excess (out of sample)</div><Pct v={p100(s.oos_mean_excess)} /><span className="text-faint"> · {s.oos_n_cohorts} cohorts</span></div>
        <div><div className="text-[11px] text-faint">Hit rate · backtest excess</div>{s.oos_hit_rate == null ? "—" : `${Math.round(100 * s.oos_hit_rate)}%`} · <Pct v={p100(s.is_mean_excess)} /></div>
      </div>
      <p className="border-t border-line px-3 py-2 text-[11px] text-muted">
        {s.eligible ? "Eligible for a verdict." : `Needs ${s.needs}.`} Rules (EVIDENCE_PROTOCOL.md, signed 25 Jul): retire if the mean excess is below zero;
        watch if the hit rate is under 45% with a non-negative mean; promotion needs a positive mean, a hit rate of at least 55% and a backtest that agrees.
      </p>
    </Panel>
  );
}

/** The weekly review table: every screen with cohorts. */
export function ReviewTable() {
  const q = useQuery({ queryKey: ["scorecards"], queryFn: fetchScorecards });
  if (q.isLoading) return <Panel title="Weekly review"><div className="p-3"><Spinner label="Scoring every tracked screen" /></div></Panel>;
  const rows = q.data ?? [];
  if (!rows.length) return null;
  const eligible = rows.filter((r) => r.eligible).length;
  return (
    <Panel title="Weekly review" right={`${rows.length} screens tracked · ${eligible} eligible for a verdict`}>
      <table className="w-full text-[12px]">
        <thead className="text-[11px] text-faint">
          <tr className="[&>th]:px-3 [&>th]:py-1.5 [&>th]:text-right [&>th:first-child]:text-left">
            <th>Screen</th><th><Term>Forward</Term></th><th><Term>Days</Term></th><th><Term>20-bar excess</Term></th><th><Term>Hit rate</Term></th><th><Term>Backtest</Term></th><th className="!text-left"><Term>Verdict</Term></th><th className="!text-left"><Term>Needs</Term></th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.spec_hash} className="border-t border-line [&>td]:px-3 [&>td]:py-1.5 [&>td]:text-right [&>td:first-child]:text-left">
              <td className="max-w-[280px] truncate" title={r.name}>{r.name}</td>
              <td className="num">{r.n_forward}{r.n_replay ? <span className="text-faint"> +{r.n_replay}r</span> : null}</td>
              <td className="num">{r.days_elapsed ?? "—"}</td>
              <td><Pct v={p100(r.oos_mean_excess)} /></td>
              <td className="num">{r.oos_hit_rate == null ? "—" : `${Math.round(100 * r.oos_hit_rate)}%`}</td>
              <td><Pct v={p100(r.is_mean_excess)} /></td>
              <td className="!text-left"><VerdictBadge s={r} /></td>
              <td className="!text-left text-[11px] text-muted">{r.eligible ? "—" : r.needs}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="border-t border-line px-3 py-2 text-[11px] text-muted">
        Verdicts are a diagnostic: nothing is archived automatically. Note anything surprising in REVIEW_LOG.md.
        <button type="button" className="ml-2 text-accent hover:underline" onClick={() => void q.refetch()}>refresh</button>
      </p>
    </Panel>
  );
}

