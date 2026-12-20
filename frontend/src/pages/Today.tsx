import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { fetchFrequent, fetchMovers, fetchPresets, fetchStatus, fetchWatchEvents, fetchWatchlist, runScreen, type Spec } from "../api/client";
import { EventLine } from "../components/Events";
import { Badge, Button, ErrorBox, fmt, Panel, Pct, Spinner } from "../components/ui";
import { actions, useApp } from "../state";
import { Term } from "../components/Term";
import { GlobalMarkets } from "../components/GlobalMarkets";

interface Pin { hash: string; name: string; english: string; spec: Spec; runs?: number; id?: string }

/** Shown when there is no screen history yet (a fresh install). */
const STARTER_PRESETS = ["support_50ema_uptrend", "golden_cross", "momentum_12_1_leaders", "breakout_volume"];

const tidy = (s: string) => s.replace(/^Screening for:\s*/i, "");

function ScreenCard({ pin, asOf }: { pin: Pin; asOf: string | null }) {
  const q = useQuery({ queryKey: ["run", pin.hash, asOf], queryFn: () => runScreen(pin.spec, asOf) });
  const top = (q.data?.matches ?? []).slice(0, 6);
  return (
    <Panel
      title={<span title={pin.english}>{tidy(pin.name)}</span>}
      right={q.data ? <Badge tone={q.data.n_matches ? "accent" : "muted"}>{q.data.n_matches} match{q.data.n_matches === 1 ? "" : "es"}</Badge> : null}
    >
      {q.isLoading && <Spinner label="Running" />}
      {q.error && <ErrorBox error={q.error} />}
      {q.data && (
        <div className="px-3 py-2">
          {top.length ? (
            <ul className="divide-y divide-line/60">
              {top.map((m) => (
                <li key={m.symbol}>
                  <button type="button" onClick={() => actions.openSymbol(m.symbol, { spec: pin.spec, name: tidy(pin.name) })} className="flex w-full items-center gap-2 py-1.5 text-left text-[12.5px] hover:text-accent">
                    <span className="w-28 shrink-0 font-mono">{m.symbol}</span>
                    <span className="min-w-0 flex-1 truncate text-muted">{m.industry ?? ""}</span>
                    <span className="w-16 text-right"><Pct v={m.ret_3m_pct} /></span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="py-3 text-xs text-muted">No matches among {q.data.universe_size} stocks on {q.data.as_of}.</p>
          )}
          <div className="mt-2 flex items-center justify-between text-[11px] text-faint">
            <span>{q.data.as_of} · {q.data.universe_size} stocks · 3M return shown</span>
            <button type="button" className="text-accent hover:underline" onClick={() => actions.editSpec(pin.spec, tidy(pin.name))}>
              Open in Screens →
            </button>
          </div>
        </div>
      )}
    </Panel>
  );
}

/** The day's most stock-specific moves, with the filing that explains them if any. */
function MoversPanel({ asOf }: { asOf: string | null }) {
  const [mine, setMine] = useState(false);
  const q = useQuery({ queryKey: ["movers", asOf, mine], queryFn: () => fetchMovers(asOf, mine) });
  return (
    <Panel
      title={<span title={q.data?.notes.join(" ")}>Stock-specific moves {q.data ? `· ${q.data.date}` : ""}</span>}
      right={
        <label className="flex items-center gap-1">
          <input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} className="accent-[var(--color-accent)]" />
          watchlist only
        </label>
      }>
      {q.isLoading && <Spinner label="Finding unusual moves" />}
      {q.error && <ErrorBox error={q.error} />}
      {q.data && (q.data.movers.length ? (
        <ul className="divide-y divide-line/60 px-3 py-1">
          {q.data.movers.map((m) => (
            <li key={m.symbol} className="py-1.5">
              <button type="button" onClick={() => actions.openSymbol(m.symbol)} className="flex w-full items-center gap-2 text-left text-[12.5px] hover:text-accent">
                <span className="w-28 shrink-0 font-mono">{m.symbol}</span>
                <span className="min-w-0 flex-1 truncate text-muted">{m.sector ?? ""}</span>
                <span className="w-14 text-right"><Pct v={100 * m.ret} /></span>
                <span className="w-24 text-right text-muted"><Term k={m.basis === "sector" ? "vs sector" : "vs index"}>vs {m.basis === "sector" ? "sector" : "index"}</Term> <Pct v={m.abnormal == null ? null : 100 * m.abnormal} /></span>
                <span className="num w-12 text-right text-muted">{m.z == null ? "" : `${fmt(Math.abs(m.z), 1)}σ`}</span>
                <span className="num w-14 text-right text-muted">{m.vol_ratio == null ? "" : `${fmt(m.vol_ratio, 1)}×`}</span>
              </button>
              {m.linked?.length ? (
                <ul className="ml-[120px]">{m.linked.map((e) => <EventLine key={e.uid} e={e} showDate={false} />)}</ul>
              ) : null}
            </li>
          ))}
        </ul>
      ) : <p className="px-3 py-4 text-xs text-muted">Nothing moved well beyond its sector on {q.data.date}.</p>)}
    </Panel>
  );
}

function WatchPanel() {
  const wl = useQuery({ queryKey: ["watchlist"], queryFn: fetchWatchlist });
  const ev = useQuery({ queryKey: ["watch-events"], queryFn: fetchWatchEvents });
  const { data: st } = useQuery({ queryKey: ["status"], queryFn: fetchStatus });
  const items = wl.data?.items ?? [];
  if (wl.isLoading) return <Panel title="Your watchlist"><div className="p-3"><Spinner /></div></Panel>;
  if (!items.length) return null;
  const d = ev.data;
  return (
    <Panel title="Your watchlist" right={<button type="button" className="hover:text-accent" onClick={() => actions.go("watchlist")}>{items.length} stocks · open →</button>}>
      <table className="w-full text-[12px]">
        <thead className="text-[11px] text-faint">
          <tr className="[&>th]:px-3 [&>th]:py-1 [&>th]:text-right [&>th:first-child]:text-left">
            <th>Stock</th><th><Term>Close</Term></th><th><Term>Day</Term></th><th><Term>Since tag</Term></th><th><Term>vs index</Term></th><th><Term>To stop</Term></th>
          </tr>
        </thead>
        <tbody>
          {[...items].sort((a, b) => (b.move_pct ?? -1e9) - (a.move_pct ?? -1e9)).slice(0, 12).map((w) => (
            <tr key={w.id} onClick={() => actions.openSymbol(w.symbol)}
              className="cursor-pointer border-t border-line/60 hover:bg-raised [&>td]:px-3 [&>td]:py-1 [&>td]:text-right [&>td:first-child]:text-left">
              <td>
                <span className="font-mono">{w.symbol}</span>
                {w.stop_hit && <Badge tone="down">stop hit</Badge>}
                {w.still_holds === false && <span className="ml-1 text-[10px] text-down" title="no longer meets the screen it was tagged from">setup broken</span>}
                {w.close == null && <span className="ml-1 text-[10px] text-faint">{w.universe_id !== st?.universe_id ? `in ${w.universe_id}` : "no data"}</span>}
              </td>
              <td className="num">{fmt(w.close, 2)}</td>
              <td><Pct v={w.day_pct} /></td>
              <td><Pct v={w.move_pct} /></td>
              <td><Pct v={w.excess_pct} /></td>
              <td>{w.stop ? <Pct v={w.to_stop_pct} /> : <span className="text-faint" title="no stop set: Edit it on the Watchlist page">—</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {d && d.symbols.length > 0 && (
        <div className="space-y-2 border-t border-line px-3 py-2">
          <div>
            <h4 className="text-[10px] uppercase tracking-wide text-faint">Events · next 3 weeks</h4>
            {d.upcoming.length ? <ul className="divide-y divide-line/60">{d.upcoming.slice(0, 6).map((e) => <EventLine key={e.uid} e={e} showSymbol />)}</ul>
              : <p className="py-1 text-xs text-muted">No board meetings, results or ex-dates scheduled.</p>}
          </div>
          <div>
            <h4 className="text-[10px] uppercase tracking-wide text-faint">Events · last week (medium and high importance)</h4>
            {d.recent.length ? <ul className="divide-y divide-line/60">{d.recent.slice(0, 6).map((e) => <EventLine key={e.uid} e={e} showSymbol />)}</ul>
              : <p className="py-1 text-xs text-muted">Nothing filed that matters.</p>}
          </div>
        </div>
      )}
    </Panel>
  );
}

function PinEditor({ all, pinned, onClose }: { all: Pin[]; pinned: string[]; onClose: () => void }) {
  const [sel, setSel] = useState<string[]>(pinned);
  const toggle = (h: string) => setSel((s) => (s.includes(h) ? s.filter((x) => x !== h) : [...s, h]));
  return (
    <Panel title="Choose pinned screens" right={<span>{sel.length} pinned</span>} className="mb-4">
      <ul className="max-h-80 overflow-auto px-3 py-2">
        {all.map((p) => (
          <li key={p.hash}>
            <label className="flex cursor-pointer items-center gap-2 py-1 text-[12.5px]">
              <input type="checkbox" checked={sel.includes(p.hash)} onChange={() => toggle(p.hash)} className="accent-[var(--color-accent)]" />
              <span className="truncate">{tidy(p.name)}</span>
              {p.runs ? <span className="text-[11px] text-faint">· run {p.runs}× recently</span> : null}
            </label>
          </li>
        ))}
      </ul>
      <div className="flex gap-2 border-t border-line px-3 py-2">
        <Button primary onClick={() => { actions.setPinned(sel); onClose(); }}>Save</Button>
        <Button onClick={() => { actions.setPinned(null); onClose(); }} title="Use your most-run screens">Reset to most-run</Button>
        <Button onClick={onClose}>Cancel</Button>
      </div>
    </Panel>
  );
}

export function Today() {
  const asOf = useApp((s) => s.asOf);
  const pinned = useApp((s) => s.pinned);
  const [editing, setEditing] = useState(false);
  const freq = useQuery({ queryKey: ["frequent"], queryFn: fetchFrequent });
  const presets = useQuery({ queryKey: ["presets"], queryFn: fetchPresets });
  const status = useQuery({ queryKey: ["status"], queryFn: fetchStatus });

  if (freq.isLoading || presets.isLoading) return <Spinner />;
  if (freq.error) return <ErrorBox error={freq.error} />;
  const frequent: Pin[] = (freq.data ?? []).map((f) => ({ hash: f.spec_hash, name: f.name, english: f.english, spec: f.spec, runs: f.runs }));
  const fromPresets: Pin[] = (presets.data ?? []).map((p) => ({ hash: p.spec_hash, name: p.name, english: p.english, spec: p.spec, id: p.id }));
  const starters = STARTER_PRESETS.map((id) => fromPresets.find((p) => p.id === id)).filter((p): p is Pin => !!p);
  const all = [...frequent, ...fromPresets.filter((p) => !frequent.some((f) => f.hash === p.hash))];
  const shown = pinned
    ? pinned.map((h) => all.find((p) => p.hash === h)).filter((p): p is Pin => !!p)
    : frequent.length ? frequent.slice(0, 6) : starters;
  const s = status.data;

  return (
    <div className="p-4">
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-lg font-semibold">Today</h1>
        {s && (
          <span className="text-xs text-muted">
            {s.universe_name}: {s.membership.members_today} stocks with data · benchmark {s.benchmark_label} ·{" "}
            {s.membership.mode === "point_in_time" ? "point-in-time membership" : "today's list applied to past dates"}
          </span>
        )}
        <div className="ml-auto">
          <Button onClick={() => setEditing((e) => !e)}>{pinned ? "Edit pinned" : "Pin screens"}</Button>
        </div>
      </div>
      {editing && <PinEditor all={all} pinned={shown.map((p) => p.hash)} onClose={() => setEditing(false)} />}
      <div className="mb-4 grid grid-cols-1 gap-3 xl:grid-cols-2">
        <WatchPanel />
        {s?.mode !== "demo" && s?.features.movers && <MoversPanel asOf={asOf} />}
        {!asOf && <GlobalMarkets />}
      </div>
      {!pinned && !editing && (
        <p className="mb-3 text-xs text-faint">
          {frequent.length
            ? "Showing your most-run screens of the last 120 days."
            : "No screen history yet, so here are four core presets."}{" "}
          Pin your own with “Pin screens”.
        </p>
      )}
      {shown.length ? (
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
          {shown.map((p) => <ScreenCard key={p.hash} pin={p} asOf={asOf} />)}
        </div>
      ) : (
        <Panel><p className="px-3 py-6 text-sm text-muted">No screens pinned yet. Choose some with “Pin screens”, or run one from Screens.</p></Panel>
      )}
    </div>
  );
}
