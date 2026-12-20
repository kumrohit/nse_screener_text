import { useMutation, useQuery } from "@tanstack/react-query";
import { fetchCohorts, fetchPresets, runBacktest, type BacktestOut, type Spec } from "../api/client";
import { ScreenPooled } from "../pages/Cohorts";
import { actions } from "../state";
import { VerdictPanel } from "./Verdict";
import { Badge, Button, ErrorBox, fmt, Panel, Pct, Spinner } from "./ui";

const p100 = (v: number | null | undefined) => (v == null ? null : 100 * v);

/** One verdict per horizon, in words: is the edge distinguishable from zero? */
function verdict(h: BacktestOut["horizons"][number]) {
  if (h.insufficient || h.ci_lo == null || h.ci_hi == null) return <Badge>too few events</Badge>;
  if (h.ci_lo > 0) return <Badge tone="up">beats the universe average</Badge>;
  if (h.ci_hi < 0) return <Badge tone="down">trails the universe average</Badge>;
  return <Badge>no clear edge</Badge>;
}

function Backtest({ d }: { d: BacktestOut }) {
  const max = Math.max(1, ...d.timeline.map((t) => t.n));
  return (
    <>
      <table className="w-full text-[12px]">
        <thead className="text-[11px] text-faint">
          <tr className="[&>th]:px-3 [&>th]:py-1.5 [&>th]:text-right [&>th:first-child]:text-left">
            <th>Hold</th><th>Events</th><th title="average return after costs">Net return</th><th title="same-date average of every stock in the universe">Universe avg</th>
            <th>Excess (mean)</th><th>Excess (median)</th><th title="share of events beating the index, net">Hit rate</th>
            <th title="bootstrap 5–95% range of the mean excess">5–95% range</th><th title="average of the worst 5% of events">Worst 5%</th><th />
          </tr>
        </thead>
        <tbody>
          {d.horizons.map((h) => (
            <tr key={h.horizon} className="border-t border-line [&>td]:px-3 [&>td]:py-1.5 [&>td]:text-right [&>td:first-child]:text-left">
              <td>{h.horizon} bars</td>
              <td className="num">{h.count}</td>
              <td><Pct v={p100(h.event_net_mean)} /></td>
              <td><Pct v={p100(h.baseline_mean)} /></td>
              <td><Pct v={p100(h.excess_net_mean)} /></td>
              <td><Pct v={p100(h.excess_net_median)} /></td>
              <td className="num">{h.hit_rate == null ? "—" : `${fmt(100 * h.hit_rate, 0)}%`}</td>
              <td className="num text-muted">{h.ci_lo == null ? "—" : `${fmt(100 * h.ci_lo)} to ${fmt(100 * (h.ci_hi ?? 0))}%`}</td>
              <td><Pct v={p100(h.worst5_mean)} /></td>
              <td>{verdict(h)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="border-t border-line px-3 py-2">
        <div className="mb-1 text-[11px] text-faint">Events per month ({d.n_events} on {d.n_symbols} stocks, one per stock per {d.cooldown} bars)</div>
        <div className="flex h-10 items-end gap-px" role="img" aria-label="events per month">
          {d.timeline.map((t) => (
            <div key={t.month} title={`${t.month}: ${t.n}`} className="min-w-[3px] flex-1 rounded-t-sm bg-accent/60" style={{ height: `${(100 * t.n) / max}%` }} />
          ))}
        </div>
        {d.timeline.length > 0 && (
          <div className="mt-0.5 flex justify-between text-[10px] text-faint"><span>{d.timeline.at(0)?.month}</span><span>{d.timeline.at(-1)?.month}</span></div>
        )}
      </div>
      {d.sensitivity.length > 0 && (
        <div className="border-t border-line px-3 py-2">
          <div className="mb-1 text-[11px] text-faint">Sensitivity: 20-bar net excess when one parameter moves (a real edge shouldn't hinge on one exact value)</div>
          <table className="text-[12px]">
            <tbody>
              {d.sensitivity.map((r) => (
                <tr key={`${r.condition_index}-${r.param}`} className="[&>td]:pr-4 [&>td]:py-0.5">
                  <td className="text-muted">#{r.condition_index + 1} {r.param}</td>
                  {r.cells.map((c) => (
                    <td key={c.step} className="text-right" title={`${c.count} events`}>
                      <span className="text-faint">{fmt(c.value, 2)}:</span> <Pct v={p100(c.mean_excess_net)} />
                    </td>
                  ))}
                  <td className="text-faint">base {fmt(r.base_value, 2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <ul className="list-disc border-t border-line py-2 pl-7 pr-3 text-[11px] text-muted">
        <li>In-sample event study: entry next open, {fmt(d.cost_pct, 2)}% round-trip cost, compared with the average stock in the universe on the same dates.</li>
        {d.survivorship_note && <li>{d.survivorship_note}</li>}
        {d.warnings.map((w) => <li key={w}>{w}</li>)}
      </ul>
    </>
  );
}

export function Evidence({ spec, specHash }: { spec: Spec; specHash: string | null }) {
  const bt = useMutation({ mutationFn: () => runBacktest(spec) });
  const presets = useQuery({ queryKey: ["presets"], queryFn: fetchPresets });
  const cohorts = useQuery({ queryKey: ["cohorts"], queryFn: fetchCohorts });
  const preset = presets.data?.find((p) => p.spec_hash === specHash);
  const mine = (cohorts.data?.cohorts ?? []).filter((c) => c.spec_hash === specHash);
  const lit = preset?.evidence as { finding?: string; caveat?: string; sources?: string[] } | null | undefined;
  const stale = bt.data && bt.data.spec_hash !== specHash;

  return (
    <div className="space-y-3">
      <Panel title="Backtest" right={bt.data && !stale ? `${fmt(bt.data.elapsed_sec, 1)}s` : undefined}>
        {!bt.data || stale ? (
          <div className="flex items-center gap-3 p-3 text-xs text-muted">
            <Button primary onClick={() => bt.mutate()} disabled={bt.isPending || !specHash}>{bt.isPending ? "Running…" : "Run backtest"}</Button>
            {bt.isPending ? <Spinner label="Replaying every date in the history" /> : <span>Every date this screen fired, with returns after costs against the index average.</span>}
          </div>
        ) : <Backtest d={bt.data} />}
        {bt.error && <ErrorBox error={bt.error} />}
      </Panel>

      {specHash && mine.length > 0 && <VerdictPanel specHash={specHash} />}
      <Panel title="Forward cohorts" right={mine.length ? <button type="button" className="hover:text-accent" onClick={() => actions.go("cohorts")}>open Cohorts →</button> : undefined}>
        {mine.length === 0 ? (
          <p className="p-3 text-xs text-muted">None yet. Run the screen and use “Track these matches” to start an out-of-sample record.</p>
        ) : (
          <ul className="divide-y divide-line text-[12px]">
            {mine.slice(0, 8).map((c) => (
              <li key={c.cohort_id} className="flex items-center gap-3 px-3 py-1.5">
                <span className="num text-muted">{c.entry_date ?? c.created.slice(0, 10)}</span>
                <span>{c.n_symbols} names</span>
                {c.mode === "replay" && <Badge>replay</Badge>}
                <span className="ml-auto">hold to date <Pct v={p100(c.current_net)} /></span>
              </li>
            ))}
          </ul>
        )}
      </Panel>
      {specHash && mine.some((c) => c.entry_date) && <ScreenPooled specHash={specHash} horizon={20} />}

      {lit?.finding && (
        <Panel title="Research behind this preset">
          <div className="space-y-1.5 p-3 text-xs text-muted">
            <p>{lit.finding}</p>
            {lit.caveat && <p className="text-faint">Caveat: {lit.caveat}</p>}
            {lit.sources?.length ? <p className="text-faint">Sources: {lit.sources.join("; ")}</p> : null}
          </div>
        </Panel>
      )}
    </div>
  );
}
