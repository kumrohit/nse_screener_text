import { useQuery, useQueryClient } from "@tanstack/react-query";
import { fetchGlobal, type GlobalOut } from "../api/client";
import { Term } from "./Term";
import { ErrorBox, fmt, Panel, Pct, Spinner } from "./ui";

const GROUPS = ["United States", "Europe", "Asia", "Commodities and currencies", "India"];

function LinkBar({ corr }: { corr: number | null | undefined }) {
  if (corr == null) return <span className="text-faint">—</span>;
  const w = Math.round(Math.abs(corr) * 48);
  return (
    <span className="inline-flex items-center justify-end gap-1.5">
      <span className="num">{corr > 0 ? "+" : ""}{fmt(corr, 2)}</span>
      <span className="inline-block h-1.5 w-12 rounded bg-line/60">
        <span className={`block h-1.5 rounded ${corr >= 0 ? "bg-up/70" : "bg-down/70"}`} style={{ width: w }} />
      </span>
    </span>
  );
}

/** Global markets that move Nifty: moves, and the measured link (same day
 * for Asia, next Indian session for what settles after 15:30 IST). */
export function GlobalMarkets() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["global"], queryFn: () => fetchGlobal(false), staleTime: 30 * 60_000 });
  const refresh = async () => qc.setQueryData(["global"], await fetchGlobal(true));
  const d = q.data as GlobalOut | undefined;
  return (
    <Panel
      title="Global markets"
      right={d ? (
        <span className="flex items-center gap-2">
          {d.nifty.day_pct != null && <span>Nifty 50 <Pct v={d.nifty.day_pct} /> on {d.nifty.last_date}</span>}
          <button type="button" className="hover:text-accent" onClick={() => void refresh()}>refresh</button>
        </span>
      ) : undefined}
    >
      {q.isLoading && <div className="p-3"><Spinner label="Fetching from Yahoo" /></div>}
      {q.error && <ErrorBox error={q.error} />}
      {d && (
        <>
          <table className="w-full text-[12px]">
            <thead className="text-[11px] text-faint">
              <tr className="[&>th]:px-3 [&>th]:py-1 [&>th]:text-right [&>th:first-child]:text-left">
                <th>Market</th><th>Last</th><th><Term>Day</Term></th><th><Term>Week</Term></th><th><Term>Month</Term></th>
                <th><Term>Corr</Term></th><th><Term>Beta</Term></th><th><Term>Timing</Term></th>
              </tr>
            </thead>
            {GROUPS.map((g) => {
              const rows = d.rows.filter((r) => r.group === g);
              if (!rows.length) return null;
              return (
                <tbody key={g}>
                  <tr><td colSpan={8} className="px-3 pb-0.5 pt-2 text-[10px] uppercase tracking-wide text-faint">{g}</td></tr>
                  {rows.map((r) => (
                    <tr key={r.ticker} className="border-t border-line/60 [&>td]:px-3 [&>td]:py-1 [&>td]:text-right [&>td:first-child]:text-left">
                      <td title={`${r.ticker} · last bar ${r.last_date}`}>{r.name}</td>
                      <td className="num">{fmt(r.last, r.is_level ? 2 : r.last > 1000 ? 0 : 2)}</td>
                      <td><Pct v={r.day_pct} /></td>
                      <td><Pct v={r.week_pct} /></td>
                      <td><Pct v={r.month_pct} /></td>
                      <td><LinkBar corr={r.corr} /></td>
                      <td className="num text-muted">{r.beta == null ? "—" : fmt(r.beta, 2)}</td>
                      <td className="whitespace-nowrap text-[11px] text-muted">{r.timing === "same day" ? "same day" : "next session"}</td>
                    </tr>
                  ))}
                </tbody>
              );
            })}
          </table>
          <p className="border-t border-line px-3 py-2 text-[11px] text-muted">
            Correlation and beta: the last year of daily returns against Nifty 50, measured both on the same day and against
            Nifty's next session; the stronger is shown. The US links to the next session, because it trades after Indian close.
            Yahoo Finance, refreshed every few hours; indicative, not a forecast.
            {d.error && <span className="text-down"> {d.error}</span>}
          </p>
        </>
      )}
    </Panel>
  );
}
