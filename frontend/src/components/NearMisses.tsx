import { useQuery } from "@tanstack/react-query";
import { fetchNearMisses, type Spec } from "../api/client";
import { actions } from "../state";
import { ErrorBox, fmt, Panel, Pct, Spinner } from "./ui";
import { Term } from "./Term";

/** Stocks failing exactly one condition: where the filter's edge is, and
 * which condition does most of the cutting. */
export function NearMisses({ spec, specHash, asOf, universe, name }: {
  spec: Spec; specHash: string; asOf: string | null; universe: string | undefined; name: string;
}) {
  const q = useQuery({
    queryKey: ["near-misses", specHash, asOf, universe],
    queryFn: () => fetchNearMisses(spec, asOf),
  });
  if (q.isLoading) return <div className="p-3"><Spinner label="Checking every stock against each condition" /></div>;
  if (q.error) return <ErrorBox error={q.error} />;
  const d = q.data!;
  if (d.note) return <p className="text-xs text-muted">{d.note}</p>;
  return (
    <div className="space-y-3">
      <Panel title={`${d.n} stock${d.n === 1 ? "" : "s"} miss by one condition · ${d.as_of}`}>
        {d.blockers.length === 0 ? <p className="p-3 text-xs text-muted">None: every stock either matches or fails two or more conditions.</p> : (
          <ul className="space-y-1 p-3 text-[12px]">
            {d.blockers.map((b) => (
              <li key={b.index} className="flex items-center gap-2">
                <span className="num w-8 text-right text-fg">{b.n}</span>
                <span className="h-1.5 rounded bg-accent/60" style={{ width: `${Math.max(4, (120 * b.n) / Math.max(...d.blockers.map((x) => x.n)))}px` }} />
                <span className="text-muted">stopped by #{b.index + 1}: {b.condition}</span>
              </li>
            ))}
          </ul>
        )}
      </Panel>
      {d.near_misses.length > 0 && (
        <Panel title="Closest candidates" right={d.n > d.near_misses.length ? `top ${d.near_misses.length} by 3M return` : "by 3M return"}>
          <table className="w-full text-[12px]">
            <thead className="text-[11px] text-faint">
              <tr className="[&>th]:px-3 [&>th]:py-1.5 [&>th]:text-left [&>th.r]:text-right">
                <th>Symbol</th><th><Term>Industry</Term></th><th className="r"><Term>Close</Term></th><th className="r"><Term>3M</Term></th><th><Term>Missed</Term></th><th>What it showed</th>
              </tr>
            </thead>
            <tbody>
              {d.near_misses.map((m) => (
                <tr key={m.symbol} onClick={() => actions.openSymbol(m.symbol, { spec, name })}
                  className="cursor-pointer border-t border-line align-top hover:bg-raised [&>td]:px-3 [&>td]:py-1.5">
                  <td className="font-mono">{m.symbol}</td>
                  <td className="text-muted">{m.industry ?? "—"}</td>
                  <td className="num text-right">{fmt(m.close, 2)}</td>
                  <td className="text-right"><Pct v={m.ret_3m_pct} /></td>
                  <td className="text-down">#{m.failed_index + 1} {m.failed}</td>
                  <td className="text-[11px] text-muted">{m.evidence}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>
      )}
    </div>
  );
}
