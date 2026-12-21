import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CandlestickSeries, ColorType, createChart, createSeriesMarkers, HistogramSeries, LineSeries, LineStyle, type Time,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { tradingViewUrl } from "../tradingview";
import { addWatch, fetchSymbol, fetchSymbolEvents, fetchWatchlist, type SymbolOut, type UnusualMove } from "../api/client";
import { EventsPanel } from "./Events";
import { IntradayChart, RANGES, type Range } from "./IntradayChart";
import { actions, useApp } from "../state";
import { Badge, Button, ErrorBox, fmt, Pct, Spinner } from "./ui";

const C = { up: "#22c55e", down: "#ef4444", line: "#222b36", muted: "#8a96a8", accent: "#f5a524" };

function Chart({ d, moves }: { d: SymbolOut; moves: UnusualMove[] }) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!el.current) return;
    const chart = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: C.muted, fontSize: 11 },
      grid: { vertLines: { color: "#161c25" }, horzLines: { color: "#161c25" } },
      rightPriceScale: { borderColor: C.line },
      timeScale: { borderColor: C.line },
      crosshair: { mode: 0 },
    });
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down,
    });
    candles.setData(d.bars.map((b) => ({ time: b.t as Time, open: b.o, high: b.h, low: b.l, close: b.c })));
    const lines: [keyof Pick<SymbolOut, "ema_20" | "ema_50" | "sma_200">, string][] = [
      ["ema_20", "#60a5fa"], ["ema_50", C.accent], ["sma_200", "#a78bfa"],
    ];
    for (const [k, color] of lines) {
      const s = chart.addSeries(LineSeries, { color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
      s.setData(d[k].map((p) => ({ time: p.t as Time, value: p.v })));
    }
    if (d.support != null)
      candles.createPriceLine({ price: d.support, color: C.up, lineStyle: LineStyle.Dashed, lineWidth: 1, title: "support" });
    if (d.resistance != null)
      candles.createPriceLine({ price: d.resistance, color: C.down, lineStyle: LineStyle.Dashed, lineWidth: 1, title: "resistance" });
    const vol = chart.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    vol.setData(d.bars.map((b) => ({ time: b.t as Time, value: b.v ?? 0, color: b.c >= b.o ? "#22c55e55" : "#ef444455" })));
    // unusual moves: arrows on the days the stock beat or lagged its sector by 3σ+
    const first = d.bars[0]?.t;
    const marks = moves
      .filter((m) => first && m.date >= first && m.abnormal != null && m.z != null && Math.abs(m.z) >= 3)
      .map((m) => ({
        time: m.date as Time,
        position: (m.abnormal! > 0 ? "belowBar" : "aboveBar") as "belowBar" | "aboveBar",
        shape: (m.abnormal! > 0 ? "arrowUp" : "arrowDown") as "arrowUp" | "arrowDown",
        color: m.events?.length ? C.accent : m.abnormal! > 0 ? C.up : C.down,
        text: m.events?.length ? "news" : "",
      }))
      .sort((a, b) => (a.time < b.time ? -1 : 1));
    if (marks.length) createSeriesMarkers(candles, marks);
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [d, moves]);
  return <div ref={el} className="h-[340px] w-full" />;
}

function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="rounded border border-line px-2 py-1.5">
      <div className="text-[10px] uppercase tracking-wide text-faint">{label}</div>
      <div className="num text-sm">{children}</div>
    </div>
  );
}

function WatchButton({ symbol }: { symbol: string }) {
  const from = useApp((s) => s.drawerSpec);
  const qc = useQueryClient();
  const wl = useQuery({ queryKey: ["watchlist"], queryFn: fetchWatchlist });
  const add = useMutation({
    mutationFn: () => addWatch({ symbol, spec: from?.spec ?? null }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["watchlist"] }),
  });
  const watched = wl.data?.items.some((i) => i.symbol === symbol && (!from || i.screen !== null));
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (e.key === "w" && !watched && !add.isPending && t.tagName !== "INPUT" && t.tagName !== "TEXTAREA") add.mutate();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [watched, add]);
  if (add.isSuccess || watched) return <Badge tone="up">Watching</Badge>;
  return (
    <div className="flex items-center gap-2">
      {add.error && <span className="max-w-60 truncate text-[11px] text-down" title={String(add.error.message)}>{add.error.message}</span>}
      <Button onClick={() => add.mutate()} disabled={add.isPending}
        title={from ? `Watch, re-checking “${from.name}” daily (w)` : "Watch (w)"}>
        {add.isPending ? "Adding…" : "Watch"}
      </Button>
    </div>
  );
}

export function SymbolDrawer() {
  const symbol = useApp((s) => s.drawer);
  const q = useQuery({ queryKey: ["symbol", symbol], queryFn: () => fetchSymbol(symbol!), enabled: !!symbol });
  const ev = useQuery({ queryKey: ["events", symbol], queryFn: () => fetchSymbolEvents(symbol!), enabled: !!symbol });
  const [range, setRange] = useState<"D" | Range>("D");
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (t.tagName === "INPUT" || t.tagName === "TEXTAREA") return;
      if (e.key === "Escape") actions.openSymbol(null);
      if (e.key === "s" && symbol) actions.sizeSymbols([symbol]);
      if (e.key === "t" && symbol) window.open(tradingViewUrl(symbol), "_blank", "noopener");
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [symbol]);
  if (!symbol) return null;
  const d = q.data;
  return (
    <aside className="fixed inset-y-0 right-0 z-40 flex w-[min(720px,100vw)] flex-col border-l border-line bg-panel shadow-2xl" aria-label={`${symbol} details`}>
      <header className="flex items-start justify-between gap-3 border-b border-line px-4 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h2 className="font-mono text-base font-semibold">{symbol}</h2>
            {d && !d.in_index_today && <Badge tone="accent">not an index member today</Badge>}
          </div>
          <p className="truncate text-xs text-muted">{d ? `${d.name ?? ""}${d.industry ? ` · ${d.industry}` : ""}` : " "}</p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <WatchButton symbol={symbol} />
          <Button onClick={() => actions.sizeSymbols([symbol])} title="Size a position (s)">Size</Button>
          <a href={tradingViewUrl(symbol)} target="_blank" rel="noopener noreferrer"
            title="Open the full chart on TradingView in a new tab (t)"
            className="rounded border border-line px-2.5 py-1 text-xs font-medium text-fg transition-colors hover:bg-raised">
            TradingView ↗
          </a>
          <button type="button" onClick={() => actions.openSymbol(null)} className="rounded px-2 py-1 text-sm text-muted hover:bg-raised hover:text-fg" aria-label="Close">
            ✕
          </button>
        </div>
      </header>
      <div className="min-h-0 flex-1 overflow-auto p-4">
        {q.isLoading && <Spinner label="Loading chart" />}
        {q.error && <ErrorBox error={q.error} />}
        {d && (
          <>
            <div className="mb-2 flex overflow-hidden rounded border border-line text-[11px] w-fit">
              {(["D", ...Object.keys(RANGES)] as ("D" | Range)[]).map((r) => (
                <button key={r} onClick={() => setRange(r)}
                  title={r === "D" ? "Daily bars" : `${RANGES[r as Range].interval} bars`}
                  className={`px-2.5 py-1 ${range === r ? "bg-raised text-accent" : "text-muted hover:text-fg"}`}>
                  {r === "D" ? "Daily" : r}
                </button>
              ))}
            </div>
            {range === "D" ? (
              <>
                <Chart d={d} moves={ev.data?.moves ?? []} />
                <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted">
                  <span><span className="text-[#60a5fa]">━</span> EMA 20</span>
                  <span><span className="text-accent">━</span> EMA 50</span>
                  <span><span className="text-[#a78bfa]">━</span> SMA 200</span>
                  <span>dashed: nearest support / resistance</span>
                  <span>arrows: unusual moves vs the sector (amber = a filing that day)</span>
                </div>
              </>
            ) : (
              <IntradayChart symbol={symbol} range={range} />
            )}
            <div className="mt-4 grid grid-cols-3 gap-2 sm:grid-cols-5">
              <Stat label="Close">₹{fmt(d.last.close, 2)}</Stat>
              <Stat label="1M"><Pct v={d.last.roc_21} /></Stat>
              <Stat label="3M"><Pct v={d.last.roc_63} /></Stat>
              <Stat label="From 52W high"><Pct v={d.last.pct_from_52w_high} /></Stat>
              <Stat label="RSI">{fmt(d.last.rsi)}</Stat>
              <Stat label="ADX">{fmt(d.last.adx)}</Stat>
              <Stat label="ATR %">{fmt(d.last.atr_pct, 2)}</Stat>
              <Stat label="Volume ratio">{fmt(d.last.vol_ratio, 2)}×</Stat>
              <Stat label="Delivery %">{fmt(d.last.delivery_pct)}</Stat>
              <Stat label="Turnover">₹{fmt(d.last.turnover_cr)} cr</Stat>
            </div>
            <EventsPanel symbol={symbol} />
            <p className="mt-4 text-[11px] text-faint">
              Latest bar · data {d.data_version}. Press w to watch, or Size to work out a position.
            </p>
          </>
        )}
      </div>
    </aside>
  );
}
