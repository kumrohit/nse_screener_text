import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import {
  createCohort, fetchFrequent, fetchPresets, fetchStatus, parseText, runScreen, validateSpec, type MatchRow, type Spec, type ValidateOut,
} from "../api/client";
import { Builder } from "../components/Builder";
import { Evidence } from "../components/Evidence";
import { FollowButton } from "../components/Follow";
import { NearMisses } from "../components/NearMisses";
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

function downloadCsv(file: string, rows: MatchRow[]) {
  const cols: (keyof MatchRow)[] = ["symbol", "name", "industry", "close", "pct_vs_ema50", "rsi", "vol_ratio", "ret_1m_pct", "ret_3m_pct", "pct_from_52w_high"];
  const cell = (v: unknown) => (v == null ? "" : /[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v));
  const csv = [cols.join(","), ...rows.map((r) => cols.map((c) => cell(r[c])).join(","))].join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
  a.download = file;
  a.click();
  URL.revokeObjectURL(a.href);
}

const STARTER: Spec = { logic: "AND", conditions: [{ type: "compare", left: "close", op: ">", right: "ema_50" }] };
const show = (s: Spec) => JSON.stringify(s, null, 2);

function Tabs<T extends string>({ value, options, onChange }: { value: T; options: [T, string][]; onChange: (v: T) => void }) {
  return (
    <div className="flex gap-1" role="tablist">
      {options.map(([k, label]) => (
        <button key={k} type="button" role="tab" aria-selected={value === k} onClick={() => onChange(k)}
          className={`rounded px-2 py-0.5 text-xs ${value === k ? "bg-raised text-fg" : "text-muted hover:text-fg"}`}>{label}</button>
      ))}
    </div>
  );
}

function Describe({ onSpec }: { onSpec: (spec: Spec, name: string) => void }) {
  const [q, setQ] = useState("");
  const parse = useMutation({ mutationFn: (t: string) => parseText(t), onSuccess: (r, t) => onSpec(r.spec, t.length > 60 ? `${t.slice(0, 59)}…` : t) });
  const go = () => q.trim().length >= 3 && parse.mutate(q.trim());
  return (
    <div>
      <div className="flex gap-2">
        <input value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && go()}
          placeholder="Describe a screen: e.g. breaking out above resistance on 2x volume, above the 200-day average"
          className="min-w-0 flex-1 rounded border border-line bg-bg px-2.5 py-1.5 text-[13px] outline-none focus:border-accent" aria-label="Describe a screen in plain English" />
        <Button onClick={go} disabled={parse.isPending || q.trim().length < 3}>{parse.isPending ? "Reading…" : "Read it"}</Button>
      </div>
      {parse.error && <ErrorBox error={parse.error} />}
      {parse.data && (
        <p className="mt-1.5 text-xs text-muted">
          Read as: <span className="text-fg">{tidy(parse.data.english)}</span>
          {(parse.data.assumptions ?? []).length > 0 && <span className="text-faint"> · filled in: {(parse.data.assumptions ?? []).join("; ")}</span>}
          <span className="text-faint"> · check the conditions below, then Run</span>
        </p>
      )}
    </div>
  );
}

export function Screens() {
  const asOf = useApp((s) => s.asOf);
  const handed = useApp((s) => s.openSpec);
  const qc = useQueryClient();
  const [name, setName] = useState(handed?.name ?? "New screen");
  const [spec, setSpec] = useState<Spec>(handed?.spec ?? STARTER);
  const [text, setText] = useState(show(handed?.spec ?? STARTER));
  const [jsonError, setJsonError] = useState<string | null>(null);
  const [editor, setEditor] = useState<"builder" | "json">("builder");
  const [tab, setTab] = useState<"matches" | "near" | "evidence">("matches");

  const load = (s: Spec, n: string) => { setName(n); setSpec(s); setText(show(s)); setJsonError(null); run.reset(); track.reset(); };
  useEffect(() => { if (handed) load(handed.spec, handed.name); // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handed]);

  const fromBuilder = (s: Spec) => { setSpec(s); setText(show(s)); setJsonError(null); };
  const fromJson = (t: string) => {
    setText(t);
    try {
      const v = JSON.parse(t) as unknown;
      if (v && typeof v === "object" && !Array.isArray(v)) { setSpec(v as Spec); setJsonError(null); }
      else setJsonError("A screen is a JSON object");
    } catch (e) { setJsonError((e as Error).message); }
  };

  const debounced = useDebounced(spec, 350);
  const check = useQuery<ValidateOut>({
    queryKey: ["validate", JSON.stringify(debounced)],
    queryFn: () => validateSpec(debounced),
  });
  const run = useMutation({ mutationFn: (s: Spec) => runScreen(s, asOf, true) });
  const track = useMutation({
    mutationFn: (symbols: string[]) => createCohort(check.data!.spec!, symbols, name, asOf),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["cohorts"] }),
  });
  const valid = !jsonError && check.data?.ok === true && JSON.stringify(debounced) === JSON.stringify(spec);
  const doRun = () => { if (valid) { run.mutate(spec); track.reset(); } };

  useEffect(() => {
    if (valid && handed) run.mutate(spec);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handed, valid]);

  // results belong to the universe they ran in: clear them on a switch
  const { data: status } = useQuery({ queryKey: ["status"], queryFn: fetchStatus });
  const uid = status?.universe_id;
  useEffect(() => { run.reset(); track.reset(); // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [uid]);

  const hash = !jsonError && check.data?.ok ? check.data.spec_hash ?? null : null;
  return (
    <div className="grid h-full grid-cols-[240px_1fr]">
      <aside className="min-h-0 border-r border-line bg-panel">
        <Library current={name} onPick={(s, n) => load(s, n)} />
      </aside>
      <div className="flex min-h-0 flex-col gap-3 overflow-auto p-4" onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); doRun(); } }}>
        <div className="flex items-center gap-3">
          <h1 className="truncate text-lg font-semibold">{name}</h1>
          {hash && <span className="font-mono text-[11px] text-faint">#{hash}</span>}
          <div className="ml-auto flex items-center gap-2">
            <FollowButton name={name} spec={spec} hash={hash} disabled={!valid} />
            <span className="text-[11px] text-faint">Ctrl+Enter</span>
            <Button primary onClick={doRun} disabled={!valid || run.isPending}>{run.isPending ? "Running…" : `Run${asOf ? ` as of ${asOf}` : ""}`}</Button>
          </div>
        </div>
        <Describe onSpec={(s, n) => { load(s, n); setEditor("builder"); }} />
        <Panel title={<Tabs value={editor} onChange={setEditor} options={[["builder", "Conditions"], ["json", "JSON"]]} />}
          right={editor === "json" ? "checked as you type" : undefined}>
          {editor === "builder" ? (
            jsonError ? <p className="p-3 text-xs text-down">The JSON has an error ({jsonError}); fix it in the JSON tab first.</p>
              : <Builder spec={spec} onChange={fromBuilder} />
          ) : (
            <textarea
              value={text}
              onChange={(e) => fromJson(e.target.value)}
              spellCheck={false}
              rows={Math.min(18, Math.max(6, text.split("\n").length))}
              className="block w-full resize-y bg-transparent px-3 py-2 font-mono text-[12px] leading-5 text-fg outline-none"
              aria-label="Screen specification (JSON)"
            />
          )}
          <div className="border-t border-line px-3 py-2 text-xs">
            {jsonError ? (
              <span className="text-down">JSON: {jsonError}</span>
            ) : check.data?.ok ? (
              <span className="text-muted"><Badge tone="up">valid</Badge> <span className="ml-1">{tidy(check.data.english ?? "")}</span></span>
            ) : check.data ? (
              <ul className="space-y-0.5 text-down">{check.data.errors.map((e) => <li key={e}>{e}</li>)}</ul>
            ) : (
              <span className="text-faint">Checking…</span>
            )}
          </div>
        </Panel>
        <Tabs value={tab} onChange={setTab} options={[["matches", run.data ? `Matches (${run.data.n_matches})` : "Matches"], ["near", "Near misses"], ["evidence", "Evidence"]]} />
        {tab === "matches" && (
          <>
            {run.error && <ErrorBox error={run.error} />}
            {!run.data && !run.isPending && !run.error && <p className="text-xs text-muted">Run the screen to see today's matches.</p>}
            {run.data && (
              <Panel
                title={`${run.data.n_matches} match${run.data.n_matches === 1 ? "" : "es"} · ${run.data.as_of}`}
                right={
                  <span className="flex items-center gap-3">
                    <span>{run.data.universe_size} stocks · data {run.data.data_version}</span>
                    {run.data.n_matches > 0 && (
                      <Button onClick={() => downloadCsv(`${name.replace(/[^\w-]+/g, "_").slice(0, 40)}_${run.data!.as_of}.csv`, run.data!.matches)}
                        title="Download these matches as CSV">CSV</Button>
                    )}
                    {run.data.n_matches > 0 && (
                      track.isSuccess ? <Badge tone="up">tracking as a cohort</Badge> : (
                        <Button onClick={() => track.mutate(run.data!.matches.map((m) => m.symbol))} disabled={track.isPending || !valid}
                          title="Freeze today's matches and follow them forward, equal weight, as out-of-sample evidence">
                          {track.isPending ? "Saving…" : "Track these matches"}
                        </Button>
                      )
                    )}
                  </span>
                }
                className="min-h-0"
              >
                {track.error && <ErrorBox error={track.error} />}
                <Table rows={run.data.matches} columns={COLUMNS} rowKey={(r) => r.symbol} onOpen={(r) => actions.openSymbol(r.symbol, { spec, name })}
                  initialSort={{ key: "ret_3m_pct", desc: true }} empty="No stock matched on that day." />
              </Panel>
            )}
          </>
        )}
        {tab === "near" && (valid && hash
          ? <NearMisses spec={spec} specHash={hash} asOf={asOf} universe={uid} name={name} />
          : <p className="text-xs text-muted">Fix the screen's errors to see its near misses.</p>)}
        {tab === "evidence" && (valid ? <Evidence spec={spec} specHash={hash} /> : <p className="text-xs text-muted">Fix the screen's errors to see its evidence.</p>)}
      </div>
    </div>
  );
}
