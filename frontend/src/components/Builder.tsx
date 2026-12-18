import { useQuery } from "@tanstack/react-query";
import { fetchCatalog, type Catalog, type Spec } from "../api/client";
import { Spinner } from "./ui";

/** Visual condition builder, driven entirely by /api/v2/catalog: each
 * condition type's JSON schema decides its fields, so a new condition
 * added to the backend shows up here with no frontend change. */

type Cond = Record<string, unknown>;
type JS = Record<string, unknown>;

const LABELS: Record<string, string> = {
  compare: "Compare two values", change: "Change over a window", cross: "Moving-average cross",
  trend: "Trend", range: "Value in a range", persistence: "Holds for N bars", proximity: "Near another value",
  threshold_cross: "Crosses a level", volume_spike: "Volume spike", rel_strength: "Relative strength vs index",
  rs_percentile: "RS percentile in universe", sector_rank: "Sector rank", sector: "Sector is", cap_tier: "Market cap tier",
  breadth: "Market breadth", support_at_ma: "Support at a moving average", near_support: "Near support",
  near_resistance: "Near resistance", breakout_resistance: "Breakout above resistance", candle: "Candle pattern",
  gap: "Gap", tight_range: "Tight range", bb_squeeze: "Bollinger squeeze", flat_base: "Flat base",
  narrow_range: "Narrow range (NR)", ttm_squeeze: "TTM squeeze", vcp: "Volatility contraction (VCP)",
  divergence: "Divergence", atr_pct_percentile: "ATR% percentile",
};

/** Starting values for a newly added condition: valid and sensible. */
const STARTERS: Record<string, Cond> = {
  compare: { left: "close", op: ">", right: "ema_50" },
  change: { field: "close", window: 21, op: ">", value_pct: 5 },
  cross: { fast: "ema_20", slow: "ema_50", direction: "above" },
  trend: { direction: "up" },
  range: { field: "rsi", min: 40, max: 70 },
  persistence: { field: "close", op: ">", value: 0, bars: 5 },
  proximity: { target: "close", ref: "ema_50", tolerance_pct: 2 },
  threshold_cross: { field: "rsi", level: 50, direction: "above" },
  volume_spike: { min_ratio: 2 },
  rel_strength: { window: 63, op: ">", value_pct: 0 },
  rs_percentile: { op: ">=", value: 80 },
  sector: { in: [] },
  cap_tier: { in: ["large"] },
  breadth: { direction: "positive" },
  support_at_ma: { ma: "ema_50" },
  near_support: { tolerance_pct: 2 },
  near_resistance: { tolerance_pct: 2 },
  tight_range: { max_range_pct: 8 },
  candle: { pattern: "bullish_engulfing" },
  gap: { direction: "up" },
  divergence: { kind: "bullish", oscillator: "rsi" },
  ttm_squeeze: { state: "fired" },
  atr_pct_percentile: { op: "<=", value: 30 },
};

const humanize = (s: string) => (s === "ma" ? "Moving average" : s).replace(/_/g, " ").replace(/\bpct\b/, "%").replace(/^./, (c) => c.toUpperCase());

type Shape = {
  hidden: boolean;          // const-only (e.g. timeframe: daily)
  nullable: boolean;
  enumVals?: string[];
  number?: { integer: boolean; min?: number; max?: number };
  array?: string[];
};

function shapeOf(p: JS): Shape {
  const opts = (p.anyOf as JS[] | undefined) ?? [p];
  const sh: Shape = { hidden: false, nullable: opts.some((o) => o.type === "null") };
  for (const o of opts) {
    if (Array.isArray(o.enum)) sh.enumVals = o.enum as string[];
    else if (o.type === "integer" || o.type === "number") {
      sh.number = {
        integer: (sh.number?.integer ?? true) && o.type === "integer",
        min: (o.minimum as number | undefined) ?? sh.number?.min,
        max: (o.maximum as number | undefined) ?? sh.number?.max,
      };
    } else if (o.type === "array") sh.array = ((o.items as JS)?.enum as string[]) ?? [];
  }
  if (opts.every((o) => "const" in o || o.type === "null") && !sh.enumVals && !sh.number) sh.hidden = true;
  return sh;
}

const input = "rounded border border-line bg-bg px-1.5 py-0.5 text-[12px] text-fg outline-none focus:border-accent";

function Field({ name, schema, value, def, required, onChange }: {
  name: string; schema: JS; value: unknown; def: unknown; required: boolean; onChange: (v: unknown) => void;
}) {
  const sh = shapeOf(schema);
  if (sh.hidden) return null;
  const label = <span className="text-[11px] text-muted">{humanize(name)}</span>;

  if (sh.array) {
    const cur = (Array.isArray(value) ? value : []) as string[];
    return (
      <div className="col-span-full">
        {label}
        <div className="mt-1 flex flex-wrap gap-1">
          {sh.array.map((v) => {
            const on = cur.includes(v);
            return (
              <button key={v} type="button" onClick={() => onChange(on ? cur.filter((x) => x !== v) : [...cur, v])}
                className={`rounded border px-1.5 py-0.5 text-[11px] ${on ? "border-accent/60 bg-accent/10 text-accent" : "border-line text-muted hover:text-fg"}`}>
                {v}
              </button>
            );
          })}
        </div>
      </div>
    );
  }

  const isNum = typeof value === "number";
  const enumSel = sh.enumVals && (!sh.number || !isNum);
  const num = (raw: string) => {
    if (raw === "") return onChange(sh.nullable && !required ? undefined : 0);
    const n = Number(raw);
    if (!Number.isNaN(n)) onChange(n);
  };
  return (
    <label className="flex flex-col gap-0.5">
      {label}
      <div className="flex gap-1">
        {sh.enumVals && (
          <select className={input} value={enumSel ? String(value ?? "") : "__num"}
            onChange={(e) => e.target.value === "__num" ? onChange(0) : onChange(e.target.value === "" ? undefined : e.target.value)}>
            {!required && <option value="">{def !== undefined ? `default (${String(def)})` : "default"}</option>}
            {sh.enumVals.map((v) => <option key={v} value={v}>{v}</option>)}
            {sh.number && <option value="__num">a number…</option>}
          </select>
        )}
        {sh.number && (!sh.enumVals || isNum) && (
          <input type="number" className={`${input} num w-24`} value={isNum ? String(value) : ""}
            placeholder={def !== undefined ? String(def) : ""} step={sh.number.integer ? 1 : "any"}
            min={sh.number.min} max={sh.number.max} onChange={(e) => num(e.target.value)} />
        )}
      </div>
    </label>
  );
}

function ConditionCard({ cond, index, cat, onChange, onRemove }: {
  cond: Cond; index: number; cat: Catalog; onChange: (c: Cond) => void; onRemove: () => void;
}) {
  const type = String(cond.type ?? "");
  const info = cat.conditions.find((c) => c.type === type);
  const props = (info?.json_schema.properties ?? {}) as Record<string, JS>;
  const req = new Set((info?.json_schema.required as string[] | undefined) ?? []);
  const defs = (cat.defaults[type] ?? {}) as Record<string, unknown>;
  const set = (k: string, v: unknown) => {
    const next = { ...cond };
    if (v === undefined) delete next[k];
    else next[k] = v;
    onChange(next);
  };
  return (
    <div className="rounded border border-line bg-bg/40 p-2">
      <div className="mb-2 flex items-center gap-2">
        <span className="num text-[11px] text-faint">{index + 1}</span>
        <select className={`${input} font-medium`} value={type}
          onChange={(e) => onChange({ type: e.target.value, ...(STARTERS[e.target.value] ?? {}) })}>
          {cat.conditions.map((c) => <option key={c.type} value={c.type}>{LABELS[c.type] ?? humanize(c.type)}</option>)}
        </select>
        {"timeframe" in props && !shapeOf(props.timeframe).hidden && (
          <select className={input} value={String(cond.timeframe ?? "")} onChange={(e) => set("timeframe", e.target.value || undefined)}>
            <option value="">daily</option>
            <option value="weekly">weekly</option>
          </select>
        )}
        <button type="button" onClick={onRemove} className="ml-auto text-[11px] text-faint hover:text-down" aria-label={`Remove condition ${index + 1}`}>remove</button>
      </div>
      {info?.description && <p className="mb-2 text-[11px] text-faint">{info.description}</p>}
      <div className="grid grid-cols-[repeat(auto-fill,minmax(130px,1fr))] gap-2">
        {Object.entries(props).filter(([k]) => k !== "type" && k !== "timeframe").map(([k, p]) => (
          <Field key={k} name={k} schema={p} value={cond[k]} def={defs[k]} required={req.has(k)} onChange={(v) => set(k, v)} />
        ))}
      </div>
    </div>
  );
}

export function Builder({ spec, onChange }: { spec: Spec; onChange: (s: Spec) => void }) {
  const cat = useQuery({ queryKey: ["catalog"], queryFn: fetchCatalog, staleTime: Infinity });
  if (cat.isLoading || !cat.data) return <div className="p-3"><Spinner label="Loading conditions" /></div>;
  const conds = (Array.isArray(spec.conditions) ? spec.conditions : []) as Cond[];
  const logic = spec.logic === "OR" ? "OR" : "AND";
  const setConds = (c: Cond[]) => onChange({ ...spec, conditions: c });
  return (
    <div className="space-y-2 p-3">
      <div className="flex items-center gap-2 text-xs text-muted">
        Match
        {(["AND", "OR"] as const).map((l) => (
          <button key={l} type="button" onClick={() => onChange({ ...spec, logic: l })}
            className={`rounded border px-2 py-0.5 ${logic === l ? "border-accent/60 text-accent" : "border-line hover:text-fg"}`}>
            {l === "AND" ? "all" : "any"}
          </button>
        ))}
        of these conditions
      </div>
      {conds.map((c, i) => (
        <ConditionCard key={i} cond={c} index={i} cat={cat.data}
          onChange={(n) => setConds(conds.map((x, j) => (j === i ? n : x)))}
          onRemove={() => setConds(conds.filter((_, j) => j !== i))} />
      ))}
      <button type="button" onClick={() => setConds([...conds, { type: "compare", ...STARTERS.compare }])}
        className="rounded border border-dashed border-line px-2 py-1 text-xs text-muted hover:border-accent hover:text-accent">
        + Add condition
      </button>
    </div>
  );
}
