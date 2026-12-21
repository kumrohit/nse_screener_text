import { useQuery } from "@tanstack/react-query";
import { tradingViewUrl } from "../tradingview";
import { ColorType, createChart, HistogramSeries, LineSeries, LineStyle, type Time } from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { fetchPairDetail, fetchPairs, fetchStatus, pairsCsvUrl, type PairDetail, type PairRow, type PairsQuery } from "../api/client";
import { Table, type Column } from "../components/Table";
import { Badge, ErrorBox, fmt, Panel, Spinner } from "../components/ui";
import { actions } from "../state";

const C = { up: "#22c55e", down: "#ef4444", line: "#222b36", muted: "#8a96a8", faint: "#5b6676", accent: "#f5a524" };
const pct = (v: number | null | undefined) => (v == null ? "—" : `${fmt(100 * v, 0)}%`);
const inr = (v: number | null | undefined) => (v == null ? "—" : `₹${fmt(v, 0)}`);

/** Tiny z trail: the last 60 bars against the +/-2 band. */
function ZSpark({ z, entry }: { z: number[]; entry: number }) {
  if (z.length < 2) return null;
  const w = 48, h = 16, lim = Math.max(entry * 1.5, ...z.map(Math.abs));
  const y = (v: number) => h / 2 - (v / lim) * (h / 2);
  const d = z.map((v, i) => `${i ? "L" : "M"}${((i / (z.length - 1 || 1)) * w).toFixed(1)},${y(v).toFixed(1)}`).join("");
  return (
    <svg width={w} height={h} className="inline-block align-middle" aria-hidden>
      <rect x={0} y={y(entry)} width={w} height={y(-entry) - y(entry)} fill="#ffffff08" />
      <line x1={0} x2={w} y1={h / 2} y2={h / 2} stroke={C.line} />
      <path d={d} fill="none" stroke={C.accent} strokeWidth={1} />
    </svg>
  );
}

function Z({ v, entry }: { v: number | null | undefined; entry: number }) {
  if (v == null) return <span className="text-faint">—</span>;
  const hot = Math.abs(v) >= entry;
  return <span className={`num ${hot ? "text-accent" : "text-fg"}`}>{v > 0 ? "+" : ""}{fmt(v, 2)}</span>;
}

/** One line on whether history backs the in-sample stats up. */
function verdict(r: PairRow): { tone: "up" | "down" | "muted"; text: string } {
  if (!r.stab_windows) return { tone: "muted", text: "No out-of-sample record (stability is computed for the shortlist only, or history is too short)." };
  const conv = r.oos_convergence, held = r.stab_coint, hedge = r.stab_hedge;
  const weak = [conv != null && conv < 0.4 && "excursions mostly did not revert",
    held != null && held < 0.5 && "cointegration rarely survived the next window",
    hedge != null && hedge < 0.5 && "the hedge ratio drifted"].filter(Boolean) as string[];
  if (!weak.length) return { tone: "up", text: `Held up out of sample over ${r.stab_windows} windows.` };
  return { tone: "down", text: `Out of sample, ${weak.join("; ")}.` };
}

function Charts({ d }: { d: PairDetail }) {
  const zEl = useRef<HTMLDivElement>(null);
  const pEl = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!zEl.current || !pEl.current) return;
    const opts = {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: C.muted, fontSize: 11 },
      grid: { vertLines: { color: "#161c25" }, horzLines: { color: "#161c25" } },
      rightPriceScale: { borderColor: C.line }, timeScale: { borderColor: C.line }, crosshair: { mode: 0 },
    } as const;
    const zc = createChart(zEl.current, opts);
    // formation window, shaded
    const shade = zc.addSeries(HistogramSeries, { priceScaleId: "shade", lastValueVisible: false, priceLineVisible: false, color: "#f5a52412" });
    zc.priceScale("shade").applyOptions({ scaleMargins: { top: 0, bottom: 0 }, visible: false });
    shade.setData(d.points.map((p) => ({ time: p.time as Time, value: p.time >= d.formation_start && p.time <= d.formation_end ? 1 : 0 })));
    const z = zc.addSeries(LineSeries, { color: C.accent, lineWidth: 2, priceLineVisible: false });
    z.setData(d.points.map((p) => ({ time: p.time as Time, value: p.z })));
    for (const [v, color, title] of [
      [d.entry_z, C.down, `+${d.entry_z}`], [-d.entry_z, C.down, `−${d.entry_z}`],
      [d.exit_z, C.faint, ""], [-d.exit_z, C.faint, ""], [0, C.muted, "mean"],
    ] as const)
      z.createPriceLine({ price: v, color, lineWidth: 1, lineStyle: v === 0 ? LineStyle.Solid : LineStyle.Dashed, title, axisLabelVisible: !!title });
    zc.timeScale().fitContent();

    const pc = createChart(pEl.current, opts);
    const s = pc.addSeries(LineSeries, { color: "#60a5fa", lineWidth: 1, priceLineVisible: false, title: d.row.short_leg });
    s.setData(d.points.map((p) => ({ time: p.time as Time, value: p.short })));
    const l = pc.addSeries(LineSeries, { color: "#a78bfa", lineWidth: 1, priceLineVisible: false, title: d.row.long_leg });
    l.setData(d.points.map((p) => ({ time: p.time as Time, value: p.long })));
    pc.timeScale().fitContent();
    // keep the two charts on the same dates
    const sync = (from: typeof zc, to: typeof zc) =>
      from.timeScale().subscribeVisibleLogicalRangeChange((r) => r && to.timeScale().setVisibleLogicalRange(r));
    sync(zc, pc); sync(pc, zc);
    return () => { zc.remove(); pc.remove(); };
  }, [d]);
  return (
    <div className="space-y-1">
      <div ref={zEl} className="h-[230px] w-full" />
      <div className="px-1 text-[11px] text-faint">Both legs rebased to 100</div>
      <div ref={pEl} className="h-[150px] w-full" />
    </div>
  );
}

function Stat({ label, children, hint }: { label: string; children: React.ReactNode; hint?: string }) {
  return (
    <div className="rounded border border-line px-2 py-1.5" title={hint}>
      <div className="text-[10px] uppercase tracking-wide text-faint">{label}</div>
      <div className="num text-sm">{children}</div>
    </div>
  );
}

function Detail({ row, entry }: { row: PairRow; entry: number }) {
  const q = useQuery({
    queryKey: ["pair", row.short_leg, row.long_leg, entry],
    queryFn: () => fetchPairDetail(row.short_leg, row.long_leg, entry),
  });
  const d = q.data;
  const v = verdict(d?.row ?? row);
  return (
    <Panel
      title={<span className="font-mono">{row.short_leg} <span className="text-faint">/</span> {row.long_leg}</span>}
      right={<span className="flex gap-2">
        <button className="hover:text-fg" onClick={() => actions.openSymbol(row.short_leg)}>{row.short_leg} chart</button>
        <button className="hover:text-fg" onClick={() => actions.openSymbol(row.long_leg)}>{row.long_leg} chart</button>
        <a className="hover:text-fg" href={tradingViewUrl(row.short_leg, row.long_leg)} target="_blank" rel="noopener noreferrer"
          title={`${row.short_leg} ÷ ${row.long_leg} price ratio on TradingView`}>Ratio on TradingView ↗</a>
      </span>}>
      {q.isLoading && <div className="p-3"><Spinner /></div>}
      {q.error && <div className="p-3"><ErrorBox error={q.error} /></div>}
      {d && (
        <div className="space-y-3 p-3">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge tone="muted">{row.sector}</Badge>
            {d.row.signal
              ? (d.row.tradeable
                ? <Badge tone="accent">signal · {d.row.direction}</Badge>
                : <Badge tone="down">untradeable this side: would need to short {row.long_leg}</Badge>)
              : <span className="text-muted">no signal (|z| below {entry})</span>}
            {d.row.days_in_signal ? <span className="text-faint">{d.row.days_in_signal} day(s) beyond ±{entry}</span> : null}
          </div>
          <Charts d={d} />
          <p className="text-[11px] text-faint">Shaded: formation window {d.formation_start} → {d.formation_end}. Mean, std and hedge ratio are frozen there; dashed lines at ±{d.entry_z} (entry) and ±{d.exit_z} (exit).</p>
          <div className="grid grid-cols-3 gap-2 xl:grid-cols-4">
            <Stat label="z now"><Z v={d.row.z_now} entry={entry} /></Stat>
            <Stat label="Half-life" hint="OU fit on the formation spread; tradable band 5–40 bars">{d.row.half_life == null ? "none" : `${fmt(d.row.half_life, 1)} bars`}{!d.row.half_life_tradable && <span className="text-faint"> · outside 5–40</span>}</Stat>
            <Stat label="Hedge ratio" hint="log(short) on log(long): a 1% move in the long leg ≈ this % in the short">{fmt(d.row.hedge_ratio, 3)}</Stat>
            <Stat label="Long per short share">{fmt(d.row.hedge_units, 3)}</Stat>
            <Stat label="EG p / BH q" hint="Engle-Granger p-value; q after false-discovery control across every pair tested">{fmt(d.row.coint_p, 3)} / {fmt(d.row.coint_q, 3)}</Stat>
            <Stat label="Short lot">{d.row.short_lot ?? "—"} <span className="text-faint">· {inr(d.row.lot_notional)}</span></Stat>
            <Stat label="Long to hedge 1 lot">{fmt(d.long_shares_per_lot, 0)} sh <span className="text-faint">· {inr(d.long_notional_per_lot)}</span></Stat>
            <Stat label="Closes">{fmt(d.short_close, 2)} / {fmt(d.long_close, 2)}</Stat>
          </div>
          <div className="rounded border border-line">
            <div className="border-b border-line px-2 py-1.5 text-[10px] uppercase tracking-wide text-faint">In sample vs out of sample</div>
            <table className="w-full text-xs">
              <tbody className="[&_td]:px-2 [&_td]:py-1 [&_td:not(:first-child)]:text-right [&_td]:num">
                <tr><td className="text-muted">|z|≥2 excursions back to |z|≤0.5 in 20 bars</td><td>{pct(d.row.convergence_rate)} <span className="text-faint">of {d.row.n_excursions}</span></td><td>{pct(d.row.oos_convergence)} <span className="text-faint">of {d.row.oos_excursions ?? 0}</span></td></tr>
                <tr><td className="text-muted">Cointegrated window still cointegrated 63 bars later</td><td className="text-faint">—</td><td>{pct(d.row.stab_coint)}</td></tr>
                <tr><td className="text-muted">Hedge ratio within ±25% next window</td><td className="text-faint">—</td><td>{pct(d.row.stab_hedge)}</td></tr>
                <tr><td className="text-muted">Tradable half-life still tradable</td><td className="text-faint">—</td><td>{pct(d.row.stab_half_life)}</td></tr>
                <tr><td className="text-muted">Spread std, out of sample ÷ formation</td><td className="text-faint">1.00</td><td>{fmt(d.row.oos_std_ratio, 2)}</td></tr>
              </tbody>
            </table>
            <p className={`border-t border-line px-2 py-1.5 text-xs ${v.tone === "up" ? "text-up" : v.tone === "down" ? "text-down" : "text-muted"}`}>{v.text}</p>
          </div>
        </div>
      )}
    </Panel>
  );
}

export function Pairs() {
  const { data: status } = useQuery({ queryKey: ["status"], queryFn: fetchStatus });
  if (status && !status.features.pairs) {
    return (
      <div className="p-4">
        <h1 className="mb-2 text-lg font-semibold">Pairs</h1>
        <p className="max-w-xl text-sm text-muted">
          Pairs need industry groups and NSE's F&amp;O list to pick same-sector pairs with a shortable leg,
          and {status.universe_name} has neither. Switch to Nifty 500 at the top to see them.
        </p>
      </div>
    );
  }
  return <PairsPage />;
}

function PairsPage() {
  const [q, setQ] = useState<PairsQuery>({ method: "distance", entry_z: 2, limit: 100, signals_only: false });
  const [sel, setSel] = useState<PairRow | null>(null);
  const res = useQuery({ queryKey: ["pairs", q], queryFn: () => fetchPairs(q) });
  const r = res.data;
  useEffect(() => { if (r && sel && !r.pairs.some((p) => p.pair === sel.pair)) setSel(null); }, [r, sel]);

  const cols: Column<PairRow>[] = [
    { key: "pair", label: "Short / long", value: (x) => x.pair, render: (x) => <span className="whitespace-nowrap font-mono">{x.short_leg}<span className="text-faint"> / </span>{x.long_leg}</span> },
    { key: "sector", label: "Sector", value: (x) => x.sector, render: (x) => <span className="block max-w-[96px] truncate text-muted" title={x.sector}>{x.sector}</span> },
    { key: "z", label: "z now", value: (x) => (x.z_now == null ? null : Math.abs(x.z_now)), align: "right",
      render: (x) => <span className="flex items-center justify-end gap-2"><ZSpark z={x.z_trail ?? []} entry={q.entry_z} /><Z v={x.z_now} entry={q.entry_z} /></span> },
    { key: "sig", label: "", value: (x) => (x.signal ? (x.tradeable ? 2 : 1) : 0),
      render: (x) => (x.signal ? (x.tradeable ? <Badge tone="accent">signal</Badge> : <span className="whitespace-nowrap"><Badge tone="down">wrong side</Badge></span>) : null) },
    { key: "hl", label: "Half-life", value: (x) => x.half_life, align: "right",
      render: (x) => <span className={x.half_life_tradable ? "" : "text-faint"}>{fmt(x.half_life, 0)}</span> },
    { key: "in", label: "Revert in", value: (x) => x.convergence_rate, render: (x) => pct(x.convergence_rate), align: "right" },
    { key: "oos", label: "Revert out", value: (x) => x.oos_convergence, align: "right",
      render: (x) => <span className={x.oos_convergence != null && x.oos_convergence < 0.4 ? "text-down" : ""}>{pct(x.oos_convergence)}</span> },
    { key: "held", label: "Coint held", value: (x) => x.stab_coint, render: (x) => pct(x.stab_coint), align: "right" },
    { key: "hedge", label: "β held", value: (x) => x.stab_hedge, render: (x) => pct(x.stab_hedge), align: "right" },
    { key: "p", label: "EG p", value: (x) => x.coint_p, render: (x) => fmt(x.coint_p, 3), align: "right" },
    { key: "q", label: "q", value: (x) => x.coint_q, render: (x) => <span className={x.coint_q != null && x.coint_q < 0.05 ? "text-up" : "text-faint"}>{fmt(x.coint_q, 2)}</span>, align: "right" },
    { key: "lot", label: "Lot value", value: (x) => x.lot_notional, render: (x) => inr(x.lot_notional), align: "right" },
  ];

  const f = r?.formation;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-3 border-b border-line bg-panel px-4 py-2 text-xs">
        <h1 className="mr-2 text-lg font-semibold">Pairs</h1>
        <div className="flex overflow-hidden rounded border border-line">
          {(["distance", "cointegration"] as const).map((m) => (
            <button key={m} onClick={() => setQ({ ...q, method: m })}
              className={`px-2 py-1 ${q.method === m ? "bg-raised text-accent" : "text-muted hover:text-fg"}`}>
              {m === "distance" ? "Distance (SSD)" : "Cointegration (q < 0.05)"}
            </button>
          ))}
        </div>
        <label className="flex items-center gap-1 text-muted">entry |z|
          <input type="number" step={0.25} min={0.5} value={q.entry_z} onChange={(e) => setQ({ ...q, entry_z: Number(e.target.value) || 2 })}
            className="num w-14 rounded border border-line bg-bg px-1 py-0.5 text-fg" />
        </label>
        <label className="flex items-center gap-1 text-muted">top
          <select value={q.limit} onChange={(e) => setQ({ ...q, limit: Number(e.target.value) })} className="rounded border border-line bg-bg px-1 py-0.5 text-fg">
            {[50, 100, 200, 500].map((n) => <option key={n}>{n}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1 text-muted">
          <input type="checkbox" checked={q.signals_only} onChange={(e) => setQ({ ...q, signals_only: e.target.checked })} className="accent-[var(--color-accent)]" />
          signals only
        </label>
        <a href={pairsCsvUrl({ ...q, signals_only: true })} className="ml-auto rounded border border-line px-2 py-1 text-fg hover:border-accent" title="Signals in the pairstrader hand-off format">pairstrader CSV</a>
      </div>
      {f && (
        <div className="flex flex-wrap gap-x-5 gap-y-1 border-b border-line px-4 py-1.5 text-[11px] text-muted">
          <span><span className="num text-fg">{fmt(f.n_formed, 0)}</span> same-sector pairs formed on {f.formation_window} bars to {f.formation_end}</span>
          <span><span className="num text-fg">{f.n_p05}</span> pass EG p &lt; 0.05 <span className="text-faint">(≈{fmt(f.expected_by_chance, 0)} by chance)</span></span>
          <span><span className={`num ${f.n_q05 ? "text-up" : "text-fg"}`}>{f.n_q05}</span> pass false-discovery control</span>
          <span>{r.n_signals} signal{r.n_signals === 1 ? "" : "s"} in the top {q.limit}</span>
          <span className="text-faint">formed {f.formed_at?.replace("T", " ")} · F&amp;O list {f.fno_file_date} ({f.n_fno})</span>
        </div>
      )}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 overflow-auto p-4 2xl:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-3">
          {res.isLoading && <Panel><div className="p-3 text-sm text-muted"><Spinner label="Loading pairs (the first formation after new data takes a minute)" /></div></Panel>}
          {res.error && <ErrorBox error={res.error} />}
          {r && r.notes[0]?.startsWith("No pair passes") && (
            <div className="rounded-md border border-accent/40 bg-accent/5 px-3 py-2 text-xs text-fg">{r.notes[0]} Distance ranking still lists the closest pairs; treat any of them as unconfirmed until the out-of-sample record backs it up.</div>
          )}
          {r && (
            <Panel title={q.method === "distance" ? "Closest pairs by normalised-price distance" : "Cointegrated after false-discovery control"}
              right={`${r.pairs.length} shown · data ${r.data_version}`}>
              <Table rows={r.pairs} columns={cols} rowKey={(x) => x.pair} onOpen={setSel}
                empty={q.signals_only ? `No pair in the top ${q.limit} is beyond ±${q.entry_z} today.` : "No pairs."} />
            </Panel>
          )}
          {r && (
            <Panel title="How to read this">
              <ul className="list-disc space-y-0.5 py-2 pl-7 pr-3 text-xs text-muted">
                {r.notes.filter((n) => !n.startsWith("No pair passes")).map((n) => <li key={n}>{n}</li>)}
                <li>“Revert in” is measured on the same bars the pair was chosen on; “Revert out” is the honest number.</li>
              </ul>
            </Panel>
          )}
        </div>
        <div className="min-w-0">
          {sel ? <Detail key={sel.pair} row={sel} entry={q.entry_z} />
            : r && <Panel><p className="p-3 text-sm text-muted">Select a pair (click, or j/k and Enter) to see its spread, hedge and out-of-sample record.</p></Panel>}
        </div>
      </div>
    </div>
  );
}
