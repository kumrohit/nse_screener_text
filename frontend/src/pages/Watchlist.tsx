import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { deleteWatch, fetchStatus, fetchWatchlist, patchWatch, type WatchItem } from "../api/client";
import { Table, type Column } from "../components/Table";
import { Badge, Button, ErrorBox, fmt, Panel, Pct, Spinner } from "../components/ui";
import { actions, useApp } from "../state";
import { Term } from "../components/Term";
import { setupTip } from "../glossary";

function Setup({ i }: { i: WatchItem }) {
  if (i.still_holds === null || i.still_holds === undefined)
    return <span className="text-faint" title={i.screen ?? "Added from the chart, no screen to re-check"}>—</span>;
  const tip = i.conditions.map((c) => `${c.holds ? "✓" : "✗"} ${c.english}`).join("\n");
  const held = i.conditions.filter((c) => c.holds).length;
  if (i.still_holds)
    return <Term tip={`Still meets every condition of the screen you added it from.\n\n${i.screen ?? ""}\n\n${tip}`} focusable={false}><Badge tone="up">holds</Badge></Term>;
  return (
    <Term tip={`Setup broken: ${setupTip(i.conditions, i.screen)}\n\nAll conditions:\n${tip}`} focusable={false}>
      <Badge tone="down">{held}/{i.conditions.length} hold</Badge>
    </Term>
  );
}

function Editor({ item, onClose }: { item: WatchItem; onClose: () => void }) {
  const qc = useQueryClient();
  const [stop, setStop] = useState(item.stop ? String(item.stop) : "");
  const [note, setNote] = useState(item.note ?? "");
  const save = useMutation({
    mutationFn: () => patchWatch(item.id, { stop: stop.trim() ? Number(stop) : 0, note }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["watchlist"] }); onClose(); },
  });
  const bad = stop.trim() !== "" && !(Number(stop) > 0);
  return (
    <Panel title={`Edit ${item.symbol}`} className="mb-3" right={<span>entry ₹{fmt(item.close_at_tag, 2)} on {item.tagged_date}</span>}>
      <div className="flex flex-wrap items-end gap-3 px-3 py-3 text-xs">
        <label className="flex flex-col gap-1">
          <span className="text-muted">Stop (₹, blank = none)</span>
          <input value={stop} onChange={(e) => setStop(e.target.value)} inputMode="decimal"
            className={`w-32 rounded border bg-bg px-2 py-1 text-fg num ${bad ? "border-down" : "border-line"}`} />
        </label>
        <label className="flex min-w-64 flex-1 flex-col gap-1">
          <span className="text-muted">Note</span>
          <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500}
            className="rounded border border-line bg-bg px-2 py-1 text-fg" />
        </label>
        <Button primary onClick={() => save.mutate()} disabled={bad || save.isPending}>Save</Button>
        <Button onClick={onClose}>Cancel</Button>
      </div>
      {item.conditions.length > 0 && (
        <ul className="border-t border-line px-3 py-2 text-xs">
          {item.conditions.map((c) => (
            <li key={c.english} className={c.holds ? "text-up" : "text-down"}>{c.holds ? "✓" : "✗"} <span className="text-fg">{c.english}</span></li>
          ))}
        </ul>
      )}
      {save.error && <ErrorBox error={save.error} />}
    </Panel>
  );
}

export function Watchlist() {
  const asOf = useApp((s) => s.asOf);
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["watchlist"], queryFn: fetchWatchlist });
  const { data: status } = useQuery({ queryKey: ["status"], queryFn: fetchStatus });
  const [editing, setEditing] = useState<WatchItem | null>(null);
  const remove = useMutation({
    mutationFn: (id: string) => deleteWatch(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["watchlist"] }),
  });

  const cols: Column<WatchItem>[] = [
    { key: "symbol", label: "Symbol", value: (r) => r.symbol, width: "120px",
      render: (r) => (
        <span className="flex items-center gap-1.5">
          <span className="font-mono">{r.symbol}</span>
          {r.close == null && r.universe_id !== status?.universe_id
            ? <span title={`Tagged in another universe (${r.universe_id}); switch to it to see prices`} className="text-[10px] text-faint">{r.universe_id}</span>
            : !r.in_index_today && <span title="Not an index member today" className="text-[10px] text-accent">ex</span>}
          {r.note && <span title={r.note} className="text-faint">✎</span>}
        </span>
      ) },
    { key: "tagged", label: "Tagged", value: (r) => r.tagged_date, render: (r) => <span className="num text-muted">{r.tagged_date}</span> },
    { key: "days", label: "Days", value: (r) => r.days_held, render: (r) => r.days_held, align: "right" },
    { key: "entry", label: "Entry", value: (r) => r.close_at_tag, render: (r) => fmt(r.close_at_tag, 2), align: "right" },
    { key: "close", label: "Close", value: (r) => r.close, render: (r) => fmt(r.close, 2), align: "right" },
    { key: "day", label: "Day", value: (r) => r.day_pct, render: (r) => <Pct v={r.day_pct} />, align: "right" },
    { key: "move", label: "Since tag", value: (r) => r.move_pct, render: (r) => <Pct v={r.move_pct} />, align: "right" },
    { key: "excess", label: "vs index", value: (r) => r.excess_pct, render: (r) => <Pct v={r.excess_pct} />, align: "right" },
    { key: "worst", label: "Worst", value: (r) => r.worst_pct, render: (r) => <Pct v={r.worst_pct} />, align: "right" },
    { key: "best", label: "Best", value: (r) => r.best_pct, render: (r) => <Pct v={r.best_pct} />, align: "right" },
    { key: "stop", label: "Stop", value: (r) => r.stop, align: "right",
      render: (r) => r.stop ? <span className={r.stop_hit ? "text-down" : ""} title={r.stop_hit ? "Stop was hit since the tag" : undefined}>{fmt(r.stop, 2)}{r.stop_hit ? " hit" : ""}</span> : <span className="text-faint">—</span> },
    { key: "tostop", label: "To stop", value: (r) => r.to_stop_pct, render: (r) => <Pct v={r.to_stop_pct} />, align: "right" },
    { key: "setup", label: "Setup", value: (r) => (r.still_holds === null || r.still_holds === undefined ? null : r.still_holds ? 1 : 0), render: (r) => <Setup i={r} /> },
    { key: "act", label: "", value: () => null, width: "120px",
      render: (r) => (
        <span className="flex justify-end gap-1" onClick={(e) => e.stopPropagation()}>
          <button type="button" className="rounded px-1.5 py-0.5 text-[11px] text-muted hover:bg-raised hover:text-fg" onClick={() => setEditing(r)}>Edit</button>
          <button type="button" className="rounded px-1.5 py-0.5 text-[11px] text-muted hover:bg-raised hover:text-down"
            onClick={() => { if (confirm(`Remove ${r.symbol} from the watchlist?`)) remove.mutate(r.id); }}>Remove</button>
        </span>
      ) },
  ];

  return (
    <div className="p-4">
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-lg font-semibold">Watchlist</h1>
        {q.data && <span className="text-xs text-muted">{q.data.items.length} names · vs index = move minus {q.data.benchmark_label} over the same days</span>}
      </div>
      {asOf && <p className="mb-3 text-xs text-accent">The watchlist always shows today's prices; the as-of date doesn't apply here.</p>}
      {editing && <Editor key={editing.id} item={editing} onClose={() => setEditing(null)} />}
      {q.isLoading && <Spinner />}
      {q.error && <ErrorBox error={q.error} />}
      {remove.error && <ErrorBox error={remove.error} />}
      {q.data && (
        <Panel>
          <Table rows={q.data.items} columns={cols} rowKey={(r) => r.id}
            onOpen={(r) => actions.openSymbol(r.symbol)} initialSort={{ key: "tagged", desc: true }}
            empty="Nothing watched yet. Open a stock from Today or Screens and press Watch (or w)." />
        </Panel>
      )}
    </div>
  );
}
