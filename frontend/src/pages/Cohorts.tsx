import { useQuery } from "@tanstack/react-query";
import { ColorType, createChart, LineSeries, type Time } from "lightweight-charts";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  fetchCohorts, fetchScreenTradeMgmt, fetchTradeMgmt, type CohortItem, type CustomRules, type StrategyOut,
  type TradeMgmt,
} from "../api/client";
import { Table, type Column } from "../components/Table";
import { ReviewTable } from "../components/Verdict";
import { Badge, Button, ErrorBox, fmt, Panel, Pct, Spinner } from "../components/ui";
import { actions } from "../state";
import { Term } from "../components/Term";

const COLORS = ["#8a96a8", "#60a5fa", "#a78bfa", "#f5a524", "#22c55e", "#ef4444"];
const pct = (v: number | null | undefined) => (v == null ? null : 100 * v);
const HORIZONS: [string, number | null][] = [["To date", null], ["5 bars", 5], ["20 bars", 20], ["60 bars", 60]];

type Summary = StrategyOut["summary"];

function Curves({ d }: { d: TradeMgmt }) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!el.current) return;
    const chart = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#8a96a8", fontSize: 11 },
      grid: { vertLines: { color: "#161c25" }, horzLines: { color: "#161c25" } },
      rightPriceScale: { borderColor: "#222b36" }, timeScale: { borderColor: "#222b36" }, crosshair: { mode: 0 },
    });
    d.strategies.forEach((s, i) => {
      const line = chart.addSeries(LineSeries, {
        color: COLORS[i % COLORS.length], lineWidth: s.rules.key === "hold" ? 2 : 1,
        priceLineVisible: false, lastValueVisible: false, title: s.rules.key,
        priceFormat: { type: "custom", formatter: (v: number) => `${v.toFixed(1)}%` },
      });
      line.setData(s.curve.map((p) => ({ time: p.t as Time, value: 100 * p.v })));
    });
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [d]);
  return <div ref={el} className="h-[240px] w-full" />;
}

function CustomEditor({ value, onRun }: { value: CustomRules | null; onRun: (r: CustomRules | null) => void }) {
  const [r, setR] = useState<CustomRules>(value ?? { stop_mult: 2.5, trail: "chandelier", trail_mult: 3, max_units: 1, trigger: "intraday" });
  const num = (k: keyof CustomRules, v: string) => setR({ ...r, [k]: v === "" ? undefined : Number(v) });
  const input = "num w-16 rounded border border-line bg-bg px-1.5 py-0.5 text-fg";
  return (
    <div className="flex flex-wrap items-end gap-3 px-3 py-2 text-xs">
      <label className="flex flex-col gap-0.5 text-muted">Stop (ATR)<input className={input} type="number" step={0.25} value={r.stop_mult ?? ""} onChange={(e) => num("stop_mult", e.target.value)} /></label>
      <label className="flex flex-col gap-0.5 text-muted">Trail
        <select className={input + " w-28"} value={r.trail ?? ""} onChange={(e) => setR({ ...r, trail: (e.target.value || undefined) as CustomRules["trail"] })}>
          <option value="">none</option><option value="chandelier">chandelier</option><option value="turtle">raise on adds</option>
        </select>
      </label>
      <label className="flex flex-col gap-0.5 text-muted">Trail (ATR)<input className={input} type="number" step={0.25} value={r.trail_mult ?? ""} onChange={(e) => num("trail_mult", e.target.value)} /></label>
      <label className="flex flex-col gap-0.5 text-muted">N-day low exit<input className={input} type="number" value={r.channel_exit ?? ""} onChange={(e) => num("channel_exit", e.target.value)} /></label>
      <label className="flex flex-col gap-0.5 text-muted">Add every (ATR)<input className={input} type="number" step={0.25} value={r.add_step ?? ""} onChange={(e) => num("add_step", e.target.value)} /></label>
      <label className="flex flex-col gap-0.5 text-muted">Max units<input className={input} type="number" min={1} max={6} value={r.max_units ?? ""} onChange={(e) => num("max_units", e.target.value)} /></label>
      <label className="flex flex-col gap-0.5 text-muted">Add size
        <select className={input + " w-24"} value={r.add_size ?? "equal"} onChange={(e) => setR({ ...r, add_size: e.target.value as CustomRules["add_size"] })}>
          <option value="equal">equal</option><option value="halving">halving</option>
        </select>
      </label>
      <label className="flex flex-col gap-0.5 text-muted">Stop fills
        <select className={input + " w-24"} value={r.trigger ?? "intraday"} onChange={(e) => setR({ ...r, trigger: e.target.value as CustomRules["trigger"] })}>
          <option value="intraday">intraday</option><option value="close">next open</option>
        </select>
      </label>
      <Button primary onClick={() => onRun(r)}>Add as “Your rules”</Button>
      {value && <Button onClick={() => onRun(null)}>Remove</Button>}
    </div>
  );
}

function SummaryTable({ rows, selected, onSelect }: {
  rows: { key: string; label: string; description: string; s: Summary; color?: string }[];
  selected?: string; onSelect?: (k: string) => void;
}) {
  return (
    <table className="w-full text-[12.5px]">
      <thead className="text-[10px] uppercase tracking-wide text-faint">
        <tr className="[&>th]:px-2 [&>th]:py-1.5 [&>th:not(:first-child)]:text-right">
          <th className="text-left">Rules</th><th><Term>Return</Term></th><th><Term>vs hold</Term></th><th><Term>Mean R</Term></th>
          <th><Term>Win</Term></th><th><Term>Stopped</Term></th><th><Term>Days</Term></th><th><Term tip="Peak money deployed per rupee of the first units: how much extra capital pyramiding needed.">Capital</Term></th><th><Term>Worst</Term></th>
        </tr>
      </thead>
      <tbody className="divide-y divide-line/60">
        {rows.map((r) => (
          <tr key={r.key} onClick={() => onSelect?.(r.key)}
            className={`[&>td]:px-2 [&>td]:py-1.5 [&>td:not(:first-child)]:num [&>td:not(:first-child)]:text-right ${onSelect ? "cursor-pointer hover:bg-raised" : ""} ${selected === r.key ? "bg-raised" : ""}`}>
            <td title={r.description}>
              <span className="flex items-center gap-2">
                {r.color && <span className="inline-block h-0.5 w-3" style={{ background: r.color }} />}
                {r.label}
              </span>
            </td>
            <td><Pct v={pct(r.s.ret)} /></td>
            <td>{r.key === "hold" ? <span className="text-faint">—</span> : <Pct v={pct(r.s.vs_hold)} />}</td>
            <td className={r.s.mean_r != null && r.s.mean_r < 0 ? "text-down" : ""}>{fmt(r.s.mean_r, 2)}</td>
            <td>{r.s.win_rate == null ? "—" : `${fmt(100 * r.s.win_rate, 0)}%`}</td>
            <td>{r.s.stopped == null ? "—" : `${fmt(100 * r.s.stopped, 0)}%`}</td>
            <td>{fmt(r.s.days_held, 0)}</td>
            <td>{fmt(r.s.peak_capital, 2)}×</td>
            <td><Pct v={pct(r.s.worst)} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function ScreenPooled({ specHash, horizon }: { specHash: string; horizon: number | null }) {
  const [replay, setReplay] = useState(false);
  const q = useQuery({ queryKey: ["screen-tm", specHash, horizon, replay], queryFn: () => fetchScreenTradeMgmt(specHash, horizon, replay) });
  return (
    <Panel title={`Across every cohort of this screen · ${horizon ?? 20} bars`}
      right={<label className="flex items-center gap-1"><input type="checkbox" checked={replay} onChange={(e) => setReplay(e.target.checked)} className="accent-[var(--color-accent)]" />include replay cohorts</label>}>
      {q.isLoading && <div className="p-3"><Spinner label="Replaying every cohort" /></div>}
      {q.error && <div className="p-3"><ErrorBox error={q.error} /></div>}
      {q.data && (
        q.data.strategies.length ? (
          <>
            <SummaryTable rows={q.data.strategies.map((s) => ({ key: s.rules.key, label: s.rules.label, description: s.rules.description, s: s.summary }))} />
            <ul className="list-disc border-t border-line py-2 pl-7 pr-3 text-[11px] text-muted">{q.data.notes.map((n) => <li key={n}>{n}</li>)}</ul>
          </>
        ) : <p className="p-3 text-xs text-muted">No {replay ? "" : "forward "}cohorts of this screen have an entry yet{replay ? "" : " (tick “include replay cohorts” to use replays)"}.</p>
      )}
    </Panel>
  );
}

function Detail({ c }: { c: CohortItem }) {
  const [horizon, setHorizon] = useState<number | null>(null);
  const [custom, setCustom] = useState<CustomRules | null>(null);
  const [editing, setEditing] = useState(false);
  const [sel, setSel] = useState("turtle");
  const q = useQuery({ queryKey: ["tm", c.cohort_id, horizon, custom], queryFn: () => fetchTradeMgmt(c.cohort_id, horizon, custom) });
  const d = q.data;
  const strat = d?.strategies.find((s) => s.rules.key === sel) ?? d?.strategies[0];
  const tradeCols: Column<StrategyOut["trades"][number]>[] = [
    { key: "symbol", label: "Symbol", value: (t) => t.symbol, render: (t) => <span className="font-mono">{t.symbol}</span> },
    { key: "entry", label: "Entry", value: (t) => t.entry_px, render: (t) => fmt(t.entry_px, 2), align: "right" },
    { key: "stop", label: "Initial stop", value: (t) => t.initial_stop, render: (t) => fmt(t.initial_stop, 2), align: "right" },
    { key: "units", label: "Units", value: (t) => t.units, render: (t) => <span title={t.adds.map((a) => `${a.date} @ ${a.px}`).join("\n")}>{t.units}</span>, align: "right" },
    { key: "exit", label: "Exit", value: (t) => t.exit_date, render: (t) => <span className="num">{t.exit_date} @ {fmt(t.exit_px, 2)}</span> },
    { key: "why", label: "Why", value: (t) => t.exit_reason, render: (t) => <span className={t.exit_reason.includes("gap") ? "text-down" : "text-muted"}>{t.exit_reason}</span> },
    { key: "days", label: "Days", value: (t) => t.days_held, align: "right" },
    { key: "ret", label: "Return", value: (t) => t.ret, render: (t) => <Pct v={100 * t.ret} />, align: "right" },
    { key: "r", label: "R", value: (t) => t.r, render: (t) => fmt(t.r, 2), align: "right" },
    { key: "mfe", label: "Best", value: (t) => t.mfe, render: (t) => <Pct v={100 * t.mfe} />, align: "right" },
    { key: "mae", label: "Worst", value: (t) => t.mae, render: (t) => <Pct v={100 * t.mae} />, align: "right" },
  ];
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="flex items-center gap-2 text-base font-semibold">{c.label}
            <Badge tone={c.mode === "forward" ? "up" : "muted"}>{c.mode === "forward" ? "forward (out of sample)" : "replay (in sample)"}</Badge>
          </h2>
          <p className="truncate text-xs text-muted" title={c.english}>{c.english}</p>
          {d && <p className="text-[11px] text-faint">{c.n_symbols} names · entry {d.entry_date} → {d.end_date}</p>}
        </div>
        <div className="flex overflow-hidden rounded border border-line text-[11px]">
          {HORIZONS.map(([label, h]) => (
            <button key={label} onClick={() => setHorizon(h)} className={`px-2.5 py-1 ${horizon === h ? "bg-raised text-accent" : "text-muted hover:text-fg"}`}>{label}</button>
          ))}
        </div>
      </div>
      {q.isLoading && <Spinner label="Replaying the cohort under each rule set" />}
      {q.error && <ErrorBox error={q.error} />}
      {d && (
        <>
          <Panel title="Hold vs ATR stops vs pyramiding" right={<button className="text-accent hover:underline" onClick={() => setEditing((e) => !e)}>{editing ? "Close editor" : "Try your own rules"}</button>}>
            {editing && <div className="border-b border-line"><CustomEditor value={custom} onRun={(r) => { setCustom(r); setEditing(false); if (r) setSel("custom"); }} /></div>}
            <SummaryTable selected={strat?.rules.key} onSelect={setSel}
              rows={d.strategies.map((s, i) => ({ key: s.rules.key, label: s.rules.label, description: s.rules.description, s: s.summary, color: COLORS[i % COLORS.length] }))} />
            <div className="border-t border-line px-2 pt-2"><Curves d={d} /></div>
            <p className="px-3 pb-2 text-[11px] text-faint">Cohort P&amp;L per rupee of first units, each rule set in its colour (Hold is the thick grey line). Click a row for its trades.</p>
          </Panel>
          {strat && (
            <Panel title={<span>{strat.rules.label} · trades</span>} right={`${strat.trades.length} names`}>
              <p className="border-b border-line px-3 py-1.5 text-[11px] text-muted">{strat.rules.description}</p>
              <Table rows={strat.trades} columns={tradeCols} rowKey={(t) => t.symbol} onOpen={(t) => actions.openSymbol(t.symbol)} />
            </Panel>
          )}
          <ScreenPooled specHash={c.spec_hash} horizon={horizon} />
          <Panel title="How to read this">
            <ul className="list-disc space-y-0.5 py-2 pl-7 pr-3 text-xs text-muted">
              {d.notes.map((n) => <li key={n}>{n}</li>)}
              <li>Costs: {d.costs_source}, plus slippage by turnover, on every buy and sell.</li>
            </ul>
          </Panel>
        </>
      )}
    </div>
  );
}

export function Cohorts() {
  const q = useQuery({ queryKey: ["cohorts"], queryFn: fetchCohorts });
  const [sel, setSel] = useState<string | null>(null);
  const [mode, setMode] = useState<"all" | "forward" | "replay">("all");
  const rows = useMemo(() => (q.data?.cohorts ?? []).filter((c) => mode === "all" || c.mode === mode), [q.data, mode]);
  const current = rows.find((c) => c.cohort_id === sel) ?? null;
  const cols: Column<CohortItem>[] = [
    { key: "label", label: "Cohort", value: (c) => c.label, render: (c) => <span className="block max-w-[150px] truncate" title={c.english}>{c.label}</span> },
    { key: "mode", label: "", value: (c) => c.mode, render: (c) => <Badge tone={c.mode === "forward" ? "up" : "muted"}>{c.mode === "forward" ? "fwd" : "replay"}</Badge> },
    { key: "entry", label: "Entry", value: (c) => c.entry_date ?? "", render: (c) => <span className="num whitespace-nowrap">{c.entry_date ?? "pending"}</span> },
    { key: "n", label: "Names", value: (c) => c.n_symbols, align: "right" },
    { key: "now", label: "Hold now", value: (c) => c.current_net, render: (c) => <Pct v={pct(c.current_net)} />, align: "right" },
  ];
  return (
    <div className="grid h-full min-h-0 grid-cols-1 xl:grid-cols-[minmax(360px,440px)_1fr]">
      <aside className="min-h-0 overflow-auto border-r border-line bg-panel">
        <div className="flex items-center justify-between gap-2 px-3 py-3">
          <h1 className="text-lg font-semibold">Cohorts</h1>
          <div className="flex overflow-hidden rounded border border-line text-[11px]">
            {(["all", "forward", "replay"] as const).map((m) => (
              <button key={m} onClick={() => setMode(m)} className={`px-2 py-0.5 ${mode === m ? "bg-raised text-accent" : "text-muted hover:text-fg"}`}>{m}</button>
            ))}
          </div>
        </div>
        {q.isLoading && <div className="p-3"><Spinner /></div>}
        {q.error && <div className="p-3"><ErrorBox error={q.error} /></div>}
        {q.data && (rows.length
          ? <Table rows={rows} columns={cols} rowKey={(c) => c.cohort_id} onOpen={(c) => setSel(c.cohort_id)} />
          : <p className="px-3 text-sm text-muted">No cohorts yet. Run a screen and press “Track these matches” (set an as-of date first for a replay cohort).</p>)}
      </aside>
      <main className="min-h-0 overflow-auto p-4">
        {current ? (
          <>
            <button type="button" onClick={() => setSel(null)} className="mb-2 text-xs text-muted hover:text-accent">← weekly review</button>
            {current.entry_date ? <Detail key={current.cohort_id} c={current} /> : <p className="text-sm text-muted">This cohort is pending: it enters at the next open.</p>}
          </>
        ) : <ReviewTable />}
      </main>
    </div>
  );
}
