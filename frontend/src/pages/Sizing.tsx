import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import {
  fetchFrequent, fetchPresets, fetchWatchlist, runSizing, type Position, type SizingIn, type SizingOut, type Spec,
} from "../api/client";
import { Table, type Column } from "../components/Table";
import { Badge, Button, ErrorBox, fmt, Panel, Pct } from "../components/ui";
import { actions, useApp } from "../state";

const tidy = (s: string) => s.replace(/^Screening for:\s*/i, "");
const inr = (v: number | null | undefined, d = 0) => (v == null ? "—" : `₹${fmt(v, d)}`);

type Source = { kind: "screen"; key: string } | { kind: "symbols" } | { kind: "watchlist" };

function Field({ label, children, hint }: { label: string; children: React.ReactNode; hint?: string }) {
  return (
    <label className="flex flex-col gap-1 text-xs">
      <span className="text-muted" title={hint}>{label}</span>
      {children}
    </label>
  );
}

const inputCls = "w-full rounded border border-line bg-bg px-2 py-1 text-fg num";

function Heat({ pct, cap }: { pct: number; cap: number | null | undefined }) {
  const max = Math.max(cap ?? 0, pct, 1) * 1.15;
  return (
    <div>
      <div className="relative h-2 rounded bg-raised">
        <div className={`h-2 rounded ${cap && pct >= cap - 0.01 ? "bg-accent" : "bg-up"}`} style={{ width: `${(100 * pct) / max}%` }} />
        {cap ? <div className="absolute -top-1 h-4 w-px bg-fg/70" style={{ left: `${(100 * cap) / max}%` }} title={`cap ${cap}%`} /> : null}
      </div>
      <div className="mt-1 text-[11px] text-faint">{fmt(pct, 2)}% of capital at risk{cap ? ` · cap ${cap}%` : ""}</div>
    </div>
  );
}

function Tile({ label, children, sub }: { label: string; children: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <div className="rounded-md border border-line bg-panel px-3 py-2">
      <div className="text-[10px] uppercase tracking-wide text-faint">{label}</div>
      <div className="num text-base">{children}</div>
      {sub && <div className="mt-0.5 text-[11px] text-faint">{sub}</div>}
    </div>
  );
}

function toCsv(r: SizingOut): string {
  const head = ["symbol", "name", "sector", "entry", "shares", "value", "pct_of_capital", "stop", "risk", "gap_pct", "round_trip_cost"];
  const rows = r.positions.map((p) => [p.symbol, p.name ?? "", p.sector, p.entry, p.shares, p.value, p.pct_of_capital, p.stop_level, p.risk, p.gap_pct ?? "", p.costs?.total ?? ""]);
  return [head, ...rows].map((row) => row.map((v) => (typeof v === "string" && v.includes(",") ? `"${v}"` : String(v))).join(",")).join("\n");
}

function download(r: SizingOut) {
  const blob = new Blob([toCsv(r)], { type: "text/csv" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `sizing_${r.as_of}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}

export function Sizing() {
  const asOf = useApp((s) => s.asOf);
  const handed = useApp((s) => s.sizeSymbols);
  const freq = useQuery({ queryKey: ["frequent"], queryFn: fetchFrequent });
  const presets = useQuery({ queryKey: ["presets"], queryFn: fetchPresets });
  const wl = useQuery({ queryKey: ["watchlist"], queryFn: fetchWatchlist });

  const screens = useMemo(() => {
    const out: { key: string; name: string; spec: Spec }[] = [];
    for (const f of freq.data ?? []) out.push({ key: f.spec_hash, name: tidy(f.name), spec: f.spec });
    for (const p of presets.data ?? []) if (!out.some((o) => o.key === p.spec_hash)) out.push({ key: p.spec_hash, name: p.name, spec: p.spec });
    return out;
  }, [freq.data, presets.data]);

  const [source, setSource] = useState<Source>({ kind: "screen", key: "" });
  const [symbols, setSymbols] = useState("");
  const [p, setP] = useState({ capital: 1_000_000, method: "risk" as SizingIn["method"], risk_pct: 1, max_positions: 10,
    max_position_pct: 15, sector_cap_pct: 30, heat_cap_pct: 6, min_ticket: 5000, realistic: true });
  const set = <K extends keyof typeof p>(k: K, v: (typeof p)[K]) => setP((x) => ({ ...x, [k]: v }));


  useEffect(() => {
    if (source.kind === "screen" && !source.key && screens[0] && !handed?.length) setSource({ kind: "screen", key: screens[0].key });
  }, [screens, source, handed]);

  const size = useMutation({ mutationFn: (body: SizingIn) => runSizing(body) });
  const baseBody = (): SizingIn => ({ ...p, as_of: asOf, heat_cap_pct: p.heat_cap_pct > 0 ? p.heat_cap_pct : null });
  // symbols handed over from the chart drawer: fill the form and size them
  // straight away (the form's own state isn't updated until next render)
  useEffect(() => {
    if (!handed?.length) return;
    setSource({ kind: "symbols" });
    setSymbols(handed.join(", "));
    size.mutate({ ...baseBody(), symbols: handed });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handed]);
  const go = () => {
    const base = baseBody();
    if (source.kind === "screen") {
      const sc = screens.find((x) => x.key === source.key);
      if (sc) size.mutate({ ...base, spec: sc.spec });
    } else if (source.kind === "watchlist") {
      size.mutate({ ...base, symbols: (wl.data?.items ?? []).map((i) => i.symbol) });
    } else {
      size.mutate({ ...base, symbols: symbols.split(/[\s,]+/).filter(Boolean) });
    }
  };

  const r = size.data;
  const cols: Column<Position>[] = [
    { key: "symbol", label: "Symbol", value: (x) => x.symbol, render: (x) => <span className="font-mono" title={x.rationale}>{x.symbol}</span>, width: "110px" },
    { key: "sector", label: "Sector", value: (x) => x.sector, render: (x) => <span className="block max-w-[170px] truncate text-muted">{x.sector}</span> },
    { key: "entry", label: "Entry", value: (x) => x.entry, render: (x) => fmt(x.entry, 2), align: "right" },
    { key: "shares", label: "Shares", value: (x) => x.shares, render: (x) => x.shares.toLocaleString("en-IN"), align: "right" },
    { key: "value", label: "Value", value: (x) => x.value, render: (x) => inr(x.value), align: "right" },
    { key: "pct", label: "% cap", value: (x) => x.pct_of_capital, render: (x) => `${fmt(x.pct_of_capital, 1)}%`, align: "right" },
    { key: "stop", label: "Stop", value: (x) => x.stop_level, render: (x) => fmt(x.stop_level, 2), align: "right" },
    { key: "risk", label: "Risk", value: (x) => x.risk, render: (x) => inr(x.risk), align: "right" },
    { key: "gap", label: "Gap p95", value: (x) => x.gap_pct, render: (x) => (x.gap_pct == null ? "—" : `${fmt(x.gap_pct, 2)}%`), align: "right" },
    { key: "cost", label: "Round trip", value: (x) => x.costs?.total, render: (x) => (x.costs ? <span title={`charges ₹${fmt(x.costs.charges, 0)} + slippage ₹${fmt(x.costs.slippage, 0)}`}>{inr(x.costs.total)} <span className="text-faint">{fmt(x.costs.pct, 2)}%</span></span> : "—"), align: "right" },
  ];

  return (
    <div className="grid h-full grid-cols-[300px_1fr]">
      <aside className="min-h-0 space-y-3 overflow-auto border-r border-line bg-panel p-3">
        <h1 className="text-lg font-semibold">Sizing</h1>
        <Field label="What to size">
          <select className={inputCls} value={source.kind === "screen" ? `s:${source.key}` : source.kind}
            onChange={(e) => { const v = e.target.value; setSource(v.startsWith("s:") ? { kind: "screen", key: v.slice(2) } : ({ kind: v } as Source)); }}>
            <optgroup label="Screens">
              {screens.map((s) => <option key={s.key} value={`s:${s.key}`}>{s.name}</option>)}
            </optgroup>
            <option value="watchlist">Watchlist ({wl.data?.items.length ?? 0})</option>
            <option value="symbols">Symbols…</option>
          </select>
        </Field>
        {source.kind === "symbols" && (
          <Field label="Symbols, best first">
            <textarea className={`${inputCls} font-mono`} rows={3} value={symbols} onChange={(e) => setSymbols(e.target.value)} placeholder="INFY, TCS, …" />
          </Field>
        )}
        <Field label="Capital (₹)"><input className={inputCls} type="number" min={1} value={p.capital} onChange={(e) => set("capital", Number(e.target.value))} /></Field>
        <Field label="Method">
          <select className={inputCls} value={p.method} onChange={(e) => set("method", e.target.value as SizingIn["method"])}>
            <option value="risk">Fixed risk per trade</option>
            <option value="inverse_vol">Inverse volatility</option>
            <option value="equal">Equal weight</option>
          </select>
        </Field>
        <Field label="Risk per trade (% of capital)">
          <div className="flex gap-1">
            {[0.5, 1, 2].map((v) => (
              <button key={v} type="button" onClick={() => set("risk_pct", v)}
                className={`rounded border px-2 py-1 text-xs ${p.risk_pct === v ? "border-accent text-accent" : "border-line text-muted hover:text-fg"}`}>{v}%</button>
            ))}
            <input className={inputCls} type="number" step={0.1} min={0.1} value={p.risk_pct} onChange={(e) => set("risk_pct", Number(e.target.value))} />
          </div>
        </Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Max positions"><input className={inputCls} type="number" min={1} value={p.max_positions} onChange={(e) => set("max_positions", Number(e.target.value))} /></Field>
          <Field label="Max per position %"><input className={inputCls} type="number" min={1} value={p.max_position_pct} onChange={(e) => set("max_position_pct", Number(e.target.value))} /></Field>
          <Field label="Sector cap %"><input className={inputCls} type="number" min={1} value={p.sector_cap_pct} onChange={(e) => set("sector_cap_pct", Number(e.target.value))} /></Field>
          <Field label="Heat cap % (0 = off)" hint="Total risk to stops across all positions"><input className={inputCls} type="number" min={0} step={0.5} value={p.heat_cap_pct} onChange={(e) => set("heat_cap_pct", Number(e.target.value))} /></Field>
        </div>
        <label className="flex items-start gap-2 text-xs">
          <input type="checkbox" className="mt-0.5 accent-[var(--color-accent)]" checked={p.realistic} onChange={(e) => set("realistic", e.target.checked)} />
          <span><span className="text-fg">Zerodha costs and gap risk</span><br /><span className="text-faint">Costs come out before shares are bought; risk per share includes each stock's 95th-percentile overnight gap-down.</span></span>
        </label>
        <Button primary onClick={go} disabled={size.isPending}>{size.isPending ? "Sizing…" : `Size${asOf ? ` as of ${asOf}` : ""}`}</Button>
      </aside>

      <div className="min-h-0 space-y-3 overflow-auto p-4">
        {size.error && <ErrorBox error={size.error} />}
        {!r && !size.isPending && <p className="text-sm text-muted">Choose what to size on the left and press Size. Sizing is a calculator with stated assumptions, not a recommendation.</p>}
        {r && (
          <>
            <div className="grid grid-cols-2 gap-3 xl:grid-cols-5">
              <Tile label="Deployed" sub={`${fmt((100 * r.summary.deployed) / r.capital, 1)}% of ${inr(r.capital)}`}>{inr(r.summary.deployed)}</Tile>
              <Tile label="Cash left" sub={r.summary.entry_costs != null ? `after ${inr(r.summary.entry_costs)} entry costs` : undefined}>{inr(r.summary.cash)}</Tile>
              <Tile label="Positions" sub={`${r.excluded.length} left out`}>{r.summary.n_positions}</Tile>
              <Tile label="Round-trip costs" sub={r.summary.round_trip_costs != null ? `${fmt((100 * r.summary.round_trip_costs) / Math.max(r.summary.deployed, 1), 2)}% of deployed` : "costs off"}>{inr(r.summary.round_trip_costs)}</Tile>
              <div className="rounded-md border border-line bg-panel px-3 py-2">
                <div className="mb-1.5 text-[10px] uppercase tracking-wide text-faint">Portfolio heat</div>
                <Heat pct={r.summary.heat_pct ?? (100 * r.summary.portfolio_risk) / r.capital} cap={p.heat_cap_pct || null} />
              </div>
            </div>
            <Panel title={`Positions · ${r.as_of}`} right={<span className="flex items-center gap-3"><span>data {r.data_version}</span><Button onClick={() => download(r)}>CSV</Button></span>}>
              <Table rows={r.positions} columns={cols} rowKey={(x) => x.symbol} onOpen={(x) => actions.openSymbol(x.symbol)} empty="Nothing could be sized with these settings." />
            </Panel>
            <div className="grid gap-3 xl:grid-cols-2">
              <Panel title="Sector exposure" right={`cap ${p.sector_cap_pct}%`}>
                <ul className="space-y-1.5 px-3 py-2">
                  {r.sectors.map((s) => (
                    <li key={s.sector} className="text-xs">
                      <div className="flex justify-between"><span className="truncate">{s.sector}</span><span className="num text-muted">{fmt(s.pct, 1)}%</span></div>
                      <div className="relative mt-0.5 h-1.5 rounded bg-raised">
                        <div className="h-1.5 rounded bg-accent/80" style={{ width: `${Math.min(100, (100 * s.pct) / Math.max(p.sector_cap_pct, 1))}%` }} />
                      </div>
                    </li>
                  ))}
                </ul>
              </Panel>
              <Panel title="Compared with equal weight" right="same caps">
                {r.baseline ? (
                  <dl className="grid grid-cols-2 gap-x-4 gap-y-1 px-3 py-2 text-xs">
                    <dt className="text-muted">Positions</dt><dd className="num">{r.summary.n_positions} vs {r.baseline_positions}</dd>
                    <dt className="text-muted">Deployed</dt><dd className="num">{inr(r.summary.deployed)} vs {inr(r.baseline.deployed)}</dd>
                    <dt className="text-muted">Risk to stops</dt><dd className="num">{inr(r.summary.portfolio_risk)} vs {inr(r.baseline.portfolio_risk)}</dd>
                    <dt className="text-muted">Largest sector</dt><dd>{r.summary.largest_sector ?? "—"} vs {r.baseline.largest_sector ?? "—"}</dd>
                  </dl>
                ) : <p className="px-3 py-2 text-xs text-muted">This is the equal-weight method.</p>}
              </Panel>
            </div>
            {r.excluded.length > 0 && (
              <Panel title={`Left out (${r.excluded.length})`}>
                <ul className="divide-y divide-line/60 px-3 py-1 text-xs">
                  {r.excluded.map((e) => <li key={e.symbol} className="flex gap-3 py-1"><span className="w-28 shrink-0 font-mono">{e.symbol}</span><span className="text-muted">{e.reason}</span></li>)}
                </ul>
              </Panel>
            )}
            <Panel title="Assumptions">
              <ul className="list-disc space-y-0.5 py-2 pl-7 pr-3 text-xs text-muted">
                {r.assumptions.map((a) => <li key={a}>{a}</li>)}
                <li>Costs: {r.costs_source}.</li>
              </ul>
              <p className="border-t border-line px-3 py-2 text-[11px] text-faint">
                <Badge tone="muted">calculator</Badge> <span className="ml-1">Position sizes follow from the stated rules; they are not a recommendation to trade. Hover a symbol for its arithmetic.</span>
              </p>
            </Panel>
            {r.positions.length > 0 && <p className="text-[11px] text-faint">Risk is the loss if every stop is hit{p.realistic ? " (with gaps and costs)" : ""}. <Pct v={-(r.summary.heat_pct ?? 0)} digits={2} /> of capital is the planned worst case, not a forecast.</p>}
          </>
        )}
      </div>
    </div>
  );
}
