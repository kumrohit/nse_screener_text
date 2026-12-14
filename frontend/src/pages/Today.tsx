import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { fetchFrequent, fetchPresets, fetchStatus, runScreen, type Spec } from "../api/client";
import { Badge, Button, ErrorBox, Panel, Pct, Spinner } from "../components/ui";
import { actions, useApp } from "../state";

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
            <span>{q.data.as_of} · {q.data.universe_size} members · 3M return shown</span>
            <button type="button" className="text-accent hover:underline" onClick={() => actions.editSpec(pin.spec, tidy(pin.name))}>
              Open in Screens →
            </button>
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
            {s.membership.members_today} Nifty 500 stocks with data · benchmark {s.benchmark_label} ·{" "}
            {s.membership.mode === "point_in_time" ? "point-in-time membership" : "today's list applied to past dates"}
          </span>
        )}
        <div className="ml-auto">
          <Button onClick={() => setEditing((e) => !e)}>{pinned ? "Edit pinned" : "Pin screens"}</Button>
        </div>
      </div>
      {editing && <PinEditor all={all} pinned={shown.map((p) => p.hash)} onClose={() => setEditing(false)} />}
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
