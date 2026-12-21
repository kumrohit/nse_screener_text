import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { fetchPicks } from "../api/client";
import { actions } from "../state";
import { Term } from "./Term";
import { Badge, ErrorBox, fmt, Panel, Pct, Spinner } from "./ui";

/** Top 5 by volume among the latest matches of your followed and most-run screens. */
export function Shortlist({ asOf }: { asOf: string | null }) {
  const [rank, setRank] = useState<"rel_volume" | "turnover">("rel_volume");
  const [floor, setFloor] = useState(5);
  const q = useQuery({ queryKey: ["picks", rank, floor, asOf], queryFn: () => fetchPicks(rank, floor, asOf) });
  const d = q.data;
  return (
    <Panel
      title={<span>Shortlist · top 5 by {rank === "rel_volume" ? "relative volume" : "value traded"}{d ? ` · ${d.as_of} close` : ""}</span>}
      right={
        <span className="flex items-center gap-2">
          <select value={rank} onChange={(e) => setRank(e.target.value as typeof rank)} aria-label="Rank by"
            className="rounded border border-line bg-bg px-1 py-0.5 text-[11px] text-fg">
            <option value="rel_volume">relative volume</option>
            <option value="turnover">value traded</option>
          </select>
          <label className="flex items-center gap-1">min ₹
            <select value={floor} onChange={(e) => setFloor(Number(e.target.value))} aria-label="Minimum daily value traded"
              className="rounded border border-line bg-bg px-1 py-0.5 text-[11px] text-fg">
              {[1, 5, 10, 25, 50].map((v) => <option key={v} value={v}>{v} cr/day</option>)}
            </select>
          </label>
        </span>
      }
    >
      {q.isLoading && <div className="p-3"><Spinner label="Running your screens" /></div>}
      {q.error && <ErrorBox error={q.error} />}
      {d && (d.picks.length === 0 ? (
        <p className="p-3 text-xs text-muted">
          {d.screens.length === 0 ? "No followed or most-run screens yet: follow one from Screens."
            : `None of the ${d.considered} matches trades at least ₹${floor} cr a day.`}
        </p>
      ) : (
        <table className="w-full text-[12px]">
          <thead className="text-[11px] text-faint">
            <tr className="[&>th]:px-3 [&>th]:py-1 [&>th]:text-right [&>th:first-child]:text-left [&>th:last-child]:text-left">
              <th>Stock</th><th><Term>Close</Term></th><th><Term>Day</Term></th><th><Term k="vol×">Vol ×</Term></th>
              <th><Term tip="Value traded on the day, ₹ crore. Median of the last 20 sessions in grey.">Traded</Term></th>
              <th><Term tip="Close minus 2 ATR(20): a volatility-based stop, the 1R level used for sizing.">2-ATR stop</Term></th><th>From screens</th>
            </tr>
          </thead>
          <tbody>
            {d.picks.map((p, i) => (
              <tr key={p.symbol} onClick={() => actions.openSymbol(p.symbol)}
                className="cursor-pointer border-t border-line/60 hover:bg-raised [&>td]:px-3 [&>td]:py-1.5 [&>td]:text-right [&>td:first-child]:text-left [&>td:last-child]:text-left">
                <td><span className="num mr-1.5 text-faint">{i + 1}</span><span className="font-mono">{p.symbol}</span>
                  {p.industry && <span className="ml-1.5 text-[11px] text-faint">{p.industry}</span>}</td>
                <td className="num">{fmt(p.close, 2)}</td>
                <td><Pct v={p.day_pct} /></td>
                <td className="num font-medium">{p.vol_ratio == null ? "—" : `${fmt(p.vol_ratio, 1)}×`}</td>
                <td className="num">{fmt(p.turnover_cr, 0)} <span className="text-faint">/ {fmt(p.avg_turnover_cr, 0)}</span></td>
                <td className="num">{fmt(p.stop, 2)}</td>
                <td className="text-[11px]">
                  {p.screens.map((s) => <Badge key={s}>{s.length > 28 ? `${s.slice(0, 27)}…` : s}</Badge>)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ))}
      {d && (
        <p className="border-t border-line px-3 py-2 text-[11px] text-muted">
          {d.considered} distinct matches across {d.screens.length} screens
          ({d.screens.map((s) => `${s.name}${s.source === "followed" ? " ★" : ""}: ${s.n_matches}`).join(" · ")}).
          ★ = followed; the rest are your most-run. {d.note}
        </p>
      )}
    </Panel>
  );
}
