import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import {
  fetchFrequent, fetchPresets, runScreen, validateSpec, type MatchRow, type Spec, type ValidateOut,
} from "../api/client";
import { Table, type Column } from "../components/Table";
import { Badge, Button, ErrorBox, fmt, Panel, Pct, Spinner } from "../components/ui";
import { actions, useApp } from "../state";

const tidy = (s: string) => s.replace(/^Screening for:\s*/i, "");

const COLUMNS: Column<MatchRow>[] = [
  { key: "symbol", label: "Symbol", value: (r) => r.symbol, render: (r) => <span className="font-mono">{r.symbol}</span>, width: "110px" },
  { key: "name", label: "Name", value: (r) => r.name, render: (r) => <span className="block max-w-[260px] truncate text-muted">{r.name ?? "—"}</span> },
  { key: "industry", label: "Industry", value: (r) => r.industry, render: (r) => <span className="block max-w-[180px] truncate text-muted">{r.industry ?? "—"}</span> },
  { key: "close", label: "Close", value: (r) => r.close, render: (r) => fmt(r.close, 2), align: "right" },
  { key: "pct_vs_ema50", label: "vs EMA50", value: (r) => r.pct_vs_ema50, render: (r) => <Pct v={r.pct_vs_ema50} />, align: "right" },
  { key: "rsi", label: "RSI", value: (r) => r.rsi, render: (r) => fmt(r.rsi), align: "right" },
  { key: "vol_ratio", label: "Vol×", value: (r) => r.vol_ratio, render: (r) => fmt(r.vol_ratio, 2), align: "right" },
  { key: "ret_1m_pct", label: "1M", value: (r) => r.ret_1m_pct, render: (r) => <Pct v={r.ret_1m_pct} />, align: "right" },
  { key: "ret_3m_pct", label: "3M", value: (r) => r.ret_3m_pct, render: (r) => <Pct v={r.ret_3m_pct} />, align: "right" },
  { key: "pct_from_52w_high", label: "From 52W high", value: (r) => r.pct_from_52w_high, render: (r) => <Pct v={r.pct_from_52w_high} />, align: "right" },
];

function useDebounced<T>(v: T, ms: number): T {
  const [d, setD] = useState(v);
  useEffect(() => {
    const t = setTimeout(() => setD(v), ms);
    return () => clearTimeout(t);
  }, [v, ms]);
  return d;
}

function Library({ onPick, current }: { onPick: (spec: Spec, name: string) => void; current: string }) {
  const presets = useQuery({ queryKey: ["presets"], queryFn: fetchPresets });
  const freq = useQuery({ queryKey: ["frequent"], queryFn: fetchFrequent });
  const groups = useMemo(() => {
    const g = new Map<string, NonNullable<typeof presets.data>>();
    for (const p of presets.data ?? []) {
      const k = p.group ?? "Other";
      g.set(k, [...(g.get(k) ?? []), p]);
    }
    return [...g.entries()];
  }, [presets.data]);
  const item = (key: string, name: string, spec: Spec, sub?: string) => (
    <li key={key}>
      <button
        type="button"
        onClick={() => onPick(spec, name)}
        className={`w-full truncate rounded px-2 py-1 text-left text-[12.5px] ${current === name ? "bg-raised text-accent" : "hover:bg-raised/60"}`}
        title={name}
      >
        {name}
        {sub && <span className="ml-1 text-[11px] text-faint">{sub}</span>}
      </button>
    </li>
  );
  return (
    <div className="flex h-full flex-col overflow-auto p-2">
      <h3 className="px-2 pb-1 pt-1 text-[11px] uppercase tracking-wide text-faint">Your screens</h3>
      <ul>{(freq.data ?? []).map((f) => item(f.spec_hash, tidy(f.name), f.spec, `${f.runs}×`))}</ul>
      {presets.isLoading && <Spinner />}
      {groups.map(([g, ps]) => (
        <div key={g}>
          <h3 className="px-2 pb-1 pt-3 text-[11px] uppercase tracking-wide text-faint">{g}</h3>
          <ul>{ps.map((p) => item(p.id, p.name, p.spec))}</ul>
        </div>
      ))}
    </div>
  );
}

const STARTER: Spec = { logic: "AND", conditions: [{ type: "compare", left: "close", op: ">", right: "ema_50" }] };

export function Screens() {
  const asOf = useApp((s) => s.asOf);
  const handed = useApp((s) => s.openSpec);
  const [name, setName] = useState(handed?.name ?? "New screen");
  const [text, setText] = useState(JSON.stringify(handed?.spec ?? STARTER, null, 2));
  useEffect(() => {
    if (handed) {
      setName(handed.name);
      setText(JSON.stringify(handed.spec, null, 2));
    }
  }, [handed]);

  const parsed = useMemo<{ spec?: Spec; error?: string }>(() => {
    try {
      const v = JSON.parse(text) as unknown;
      return v && typeof v === "object" && !Array.isArray(v) ? { spec: v as Spec } : { error: "A screen is a JSON object" };
    } catch (e) {
      return { error: (e as Error).message };
    }
  }, [text]);
  const debounced = useDebounced(parsed.spec, 350);
  const check = useQuery<ValidateOut>({
    queryKey: ["validate", JSON.stringify(debounced)],
    queryFn: () => validateSpec(debounced!),
    enabled: !!debounced,
  });
  const run = useMutation({ mutationFn: (spec: Spec) => runScreen(spec, asOf) });
  const canRun = !!parsed.spec && check.data?.ok === true;
  const doRun = () => canRun && run.mutate(parsed.spec!);

  useEffect(() => {
    if (canRun && handed) run.mutate(parsed.spec!);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handed, canRun]);

  return (
    <div className="grid h-full grid-cols-[240px_1fr]">
      <aside className="min-h-0 border-r border-line bg-panel">
        <Library current={name} onPick={(spec, n) => { setName(n); setText(JSON.stringify(spec, null, 2)); run.reset(); }} />
      </aside>
      <div className="flex min-h-0 flex-col gap-3 overflow-auto p-4">
        <div className="flex items-center gap-3">
          <h1 className="truncate text-lg font-semibold">{name}</h1>
          {check.data?.spec_hash && <span className="font-mono text-[11px] text-faint">#{check.data.spec_hash}</span>}
          <div className="ml-auto flex items-center gap-2">
            <span className="text-[11px] text-faint">Ctrl+Enter</span>
            <Button primary onClick={doRun} disabled={!canRun || run.isPending}>{run.isPending ? "Running…" : `Run${asOf ? ` as of ${asOf}` : ""}`}</Button>
          </div>
        </div>
        <Panel title="Specification" right="JSON · checked as you type">
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); doRun(); } }}
            spellCheck={false}
            rows={Math.min(18, Math.max(6, text.split("\n").length))}
            className="block w-full resize-y bg-transparent px-3 py-2 font-mono text-[12px] leading-5 text-fg outline-none"
            aria-label="Screen specification (JSON)"
          />
          <div className="border-t border-line px-3 py-2 text-xs">
            {parsed.error ? (
              <span className="text-down">JSON: {parsed.error}</span>
            ) : check.data?.ok ? (
              <span className="text-muted"><Badge tone="up">valid</Badge> <span className="ml-1">{tidy(check.data.english ?? "")}</span></span>
            ) : check.data ? (
              <ul className="space-y-0.5 text-down">{check.data.errors.map((e) => <li key={e}>{e}</li>)}</ul>
            ) : (
              <span className="text-faint">Checking…</span>
            )}
          </div>
        </Panel>
        {run.error && <ErrorBox error={run.error} />}
        {run.data && (
          <Panel
            title={`${run.data.n_matches} match${run.data.n_matches === 1 ? "" : "es"}`}
            right={`${run.data.as_of} · ${run.data.universe_size} index members · data ${run.data.data_version}`}
            className="min-h-0"
          >
            <Table rows={run.data.matches} columns={COLUMNS} rowKey={(r) => r.symbol} onOpen={(r) => actions.openSymbol(r.symbol, parsed.spec ? { spec: parsed.spec, name } : null)}
              initialSort={{ key: "ret_3m_pct", desc: true }} empty="No stock matched on that day." />
          </Panel>
        )}
      </div>
    </div>
  );
}
