import { useQuery } from "@tanstack/react-query";
import { CandlestickSeries, ColorType, createChart, HistogramSeries, LineSeries, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useRef } from "react";
import { fetchIntraday, type IntradayOut } from "../api/client";
import { ErrorBox, fmt, Spinner } from "./ui";

export const RANGES = {
  "1D": { interval: "5m", days: 1 },
  "5D": { interval: "5m", days: 5 },
  "1M": { interval: "15m", days: 30 },
  "1Y": { interval: "60m", days: 365 },
} as const;
export type Range = keyof typeof RANGES;

const C = { up: "#22c55e", down: "#ef4444", line: "#222b36", muted: "#8a96a8" };

function Chart({ d, vwap }: { d: IntradayOut; vwap: boolean }) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!el.current) return;
    const chart = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: C.muted, fontSize: 11 },
      grid: { vertLines: { color: "#161c25" }, horzLines: { color: "#161c25" } },
      rightPriceScale: { borderColor: C.line },
      // times are IST wall-clock encoded as UTC, so the axis reads in IST
      timeScale: { borderColor: C.line, timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
    });
    const candles = chart.addSeries(CandlestickSeries, { upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down });
    candles.setData(d.bars.map((b) => ({ time: b.t as UTCTimestamp, open: b.o, high: b.h, low: b.l, close: b.c })));
    if (vwap) {
      const v = chart.addSeries(LineSeries, { color: "#f5a524", lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
      v.setData(d.bars.map((b) => ({ time: b.t as UTCTimestamp, value: b.vwap })));
    }
    const vol = chart.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    vol.setData(d.bars.map((b) => ({ time: b.t as UTCTimestamp, value: b.v, color: b.c >= b.o ? "#22c55e55" : "#ef444455" })));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [d, vwap]);
  return <div ref={el} className="h-[340px] w-full" />;
}

export function IntradayChart({ symbol, range }: { symbol: string; range: Range }) {
  const { interval, days } = RANGES[range];
  const q = useQuery({
    queryKey: ["intraday", symbol, interval, days],
    queryFn: () => fetchIntraday(symbol, interval, days),
    refetchInterval: 5 * 60_000,
  });
  if (q.isLoading) return <div className="h-[340px]"><Spinner label="Loading intraday bars" /></div>;
  if (q.error) return <ErrorBox error={q.error} />;
  const d = q.data!;
  if (!d.bars.length) return <p className="py-10 text-center text-sm text-muted">No intraday bars returned for {symbol}.</p>;
  const last = d.sessions[d.sessions.length - 1];
  return (
    <>
      <Chart d={d} vwap={interval !== "60m"} />
      <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
        {interval !== "60m" && <span><span className="text-accent">━</span> VWAP (resets daily)</span>}
        {last && (
          <span>
            {last.date}: O {fmt(last.open, 2)} H {fmt(last.high, 2)} L {fmt(last.low, 2)} C {fmt(last.close, 2)} · vol {fmt(last.volume, 0)}
            {last.or_high != null && <> · first 30 min {fmt(last.or_low, 2)}–{fmt(last.or_high, 2)}</>}
            {last.close_30m_volume_share != null && <> · last 30 min {fmt(100 * last.close_30m_volume_share, 0)}% of volume</>}
          </span>
        )}
        <span className="text-faint">
          {d.interval} bars · {d.source}{d.fetched_at ? ` · fetched ${d.fetched_at.replace("T", " ")}` : ""}{d.stale ? " · couldn't refresh, showing cache" : ""} · delayed
        </span>
      </div>
    </>
  );
}
