import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { fetchSymbolEvents, type EventItem, type SymbolEvents, type UnusualMove } from "../api/client";
import { Badge, ErrorBox, fmt, Pct, Spinner } from "./ui";
import { Term } from "./Term";

const LABEL: Record<string, string> = {
  results: "Results", rating: "Rating", "m&a": "M&A", management: "Management",
  regulatory: "Regulatory", default: "Default", disruption: "Disruption",
  orders: "Order", fund_raising: "Fund raising", pledge: "Pledge", buyback: "Buyback",
  corporate_action: "Corp. action", board_meeting: "Board meeting", guidance: "Update",
  deal: "Deal", insider_buy: "Insider buy", insider_sell: "Insider sell", fno_ban: "F&O ban",
  stake_change: "Stake change", operations: "Operations", press_release: "Press release",
  presentation: "Presentation", agreement: "Agreement",
  noise: "Routine", other: "Filing",
};

export function ImportanceDot({ level }: { level: EventItem["importance"] }) {
  const c = level === "high" ? "bg-accent" : level === "medium" ? "bg-fg/60" : "bg-faint";
  return <span className={`inline-block size-1.5 shrink-0 rounded-full ${c}`} title={`${level} importance`} />;
}

export function EventLine({ e, showSymbol = false, showDate = true }: { e: EventItem; showSymbol?: boolean; showDate?: boolean }) {
  return (
    <li className="flex items-start gap-2 py-1.5 text-[12.5px]">
      <span className="mt-1.5"><ImportanceDot level={e.importance} /></span>
      {showDate && <span className="num w-[84px] shrink-0 whitespace-nowrap text-muted">{e.date}</span>}
      {showSymbol && <span className="w-24 shrink-0 font-mono">{e.symbol}</span>}
      <span className="shrink-0"><Badge tone={e.importance === "high" ? "accent" : "muted"}>{LABEL[e.category] ?? e.category}</Badge></span>
      <span className="min-w-0 flex-1">
        {e.url ? <a href={e.url} target="_blank" rel="noreferrer" className="hover:text-accent hover:underline">{e.title}</a> : e.title}
        {e.value_cr ? <span className="ml-1 text-faint">· ₹{fmt(e.value_cr, 1)} cr</span> : null}
        {e.time ? <span className="ml-1 text-faint">· {e.time}</span> : null}
        {e.detail ? <span className="block truncate text-[11px] text-faint" title={e.detail}>{e.detail}</span> : null}
      </span>
    </li>
  );
}

function MoveLine({ m, byUid }: { m: UnusualMove; byUid: Map<string, EventItem> }) {
  const linked = (m.events ?? []).map((u) => byUid.get(u)).filter((x): x is EventItem => !!x);
  return (
    <li className="py-1.5 text-[12.5px]">
      <div className="flex items-center gap-3">
        <span className="num w-[84px] shrink-0 whitespace-nowrap text-muted">{m.date}</span>
        <span className="w-14 text-right"><Pct v={100 * m.ret} /></span>
        <span className="w-28 text-muted" title={`expected ${fmt(100 * (m.expected ?? 0), 1)}% from the ${m.basis}`}>
          <Term k={m.basis === "sector" ? "vs sector" : "vs index"}>vs {m.basis}</Term>: <Pct v={m.abnormal == null ? null : 100 * m.abnormal} />
        </span>
        <span className="num w-14 text-muted">{m.z == null ? "" : <Term tip="How unusual the stock-specific move was: the abnormal return divided by its own typical daily size over the last 60 sessions. 3σ or more is rare.">{`${fmt(m.z, 1)}σ`}</Term>}</span>
        <span className="num w-16 text-muted" title="volume / 50-day median">{m.vol_ratio == null ? "" : `${fmt(m.vol_ratio, 1)}× vol`}</span>
      </div>
      {linked.length ? (
        <ul className="ml-[96px]">{linked.map((e) => <EventLine key={e.uid} e={e} showDate={false} />)}</ul>
      ) : (
        <p className="ml-[96px] text-[11px] text-faint">No filing that day or the day before.</p>
      )}
    </li>
  );
}

const FILTERS = [["high", "High"], ["medium", "High + medium"], ["low", "All"]] as const;

export function EventsPanel({ symbol }: { symbol: string }) {
  const q = useQuery({ queryKey: ["events", symbol], queryFn: () => fetchSymbolEvents(symbol) });
  const [level, setLevel] = useState<"high" | "medium" | "low">("medium");
  if (q.isLoading) return <Spinner label="Loading events" />;
  if (q.error) return <ErrorBox error={q.error} />;
  const d = q.data as SymbolEvents;
  const keep = (e: EventItem) => level === "low" || e.importance === "high" || (level === "medium" && e.importance === "medium");
  const byUid = new Map(d.recent.map((e) => [e.uid, e]));
  const recent = d.recent.filter(keep);
  const failing = d.sources.filter((s) => s.ok === false);
  return (
    <section className="mt-5 space-y-4">
      <div className="flex items-center justify-between">
        <h3 className="text-[13px] font-medium">Events</h3>
        <div className="flex overflow-hidden rounded border border-line text-[11px]">
          {FILTERS.map(([k, label]) => (
            <button key={k} onClick={() => setLevel(k)} className={`px-2 py-0.5 ${level === k ? "bg-raised text-accent" : "text-muted hover:text-fg"}`}>{label}</button>
          ))}
        </div>
      </div>
      {d.notes.map((n) => <p key={n} className="rounded border border-accent/40 bg-accent/5 px-2 py-1.5 text-xs">{n}</p>)}
      <div>
        <h4 className="mb-1 text-[10px] uppercase tracking-wide text-faint">Coming up</h4>
        {d.upcoming.length ? <ul className="divide-y divide-line/60">{d.upcoming.map((e) => <EventLine key={e.uid} e={e} />)}</ul>
          : <p className="text-xs text-muted">Nothing scheduled in the next 60 days.</p>}
      </div>
      <div>
        <h4 className="mb-1 text-[10px] uppercase tracking-wide text-faint" title="Days the stock moved at least 2% beyond its sector (or beta × index), and either 3σ of its usual gap or on 6× its usual volume">
          Unusual moves · last 6 months
        </h4>
        {d.moves.length ? <ul className="divide-y divide-line/60">{d.moves.map((m) => <MoveLine key={m.date} m={m} byUid={byUid} />)}</ul>
          : <p className="text-xs text-muted">None in the last 6 months: no day moved 2%+ beyond its sector with a 3σ move or 6× volume.</p>}
      </div>
      <div>
        <h4 className="mb-1 text-[10px] uppercase tracking-wide text-faint">Filings, deals and insider trades · last 6 months</h4>
        {recent.length ? <ul className="divide-y divide-line/60">{recent.map((e) => <EventLine key={e.uid} e={e} />)}</ul>
          : <p className="text-xs text-muted">Nothing at this importance level.</p>}
      </div>
      {failing.length > 0 && (
        <p className="text-[11px] text-faint">Not refreshed on the last update: {failing.map((s) => s.name).join(", ")} ({failing[0]?.error ?? "error"}).</p>
      )}
    </section>
  );
}
