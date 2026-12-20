import { Term } from "./Term";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";

export interface Column<T> {
  key: string;
  label: string;
  /** value used for sorting */
  value: (row: T) => number | string | null | undefined;
  render?: (row: T) => ReactNode;
  align?: "left" | "right";
  width?: string;
}

/** Dense sortable table. Keyboard: j/k move, Enter opens. */
export function Table<T>({ rows, columns, rowKey, onOpen, initialSort, empty = "Nothing to show" }: {
  rows: T[];
  columns: Column<T>[];
  rowKey: (row: T) => string;
  onOpen?: (row: T) => void;
  initialSort?: { key: string; desc: boolean };
  empty?: string;
}) {
  const [sort, setSort] = useState(initialSort ?? null);
  const [cursor, setCursor] = useState(0);
  const body = useRef<HTMLTableSectionElement>(null);

  const sorted = useMemo(() => {
    if (!sort) return rows;
    const col = columns.find((c) => c.key === sort.key);
    if (!col) return rows;
    const out = [...rows];
    out.sort((a, b) => {
      const x = col.value(a), y = col.value(b);
      if (x === y) return 0;
      if (x === null || x === undefined) return 1;      // blanks last
      if (y === null || y === undefined) return -1;
      const c = x < y ? -1 : 1;
      return sort.desc ? -c : c;
    });
    return out;
  }, [rows, columns, sort]);

  useEffect(() => setCursor(0), [rows]);
  useEffect(() => {
    body.current?.querySelector<HTMLElement>(`[data-i="${cursor}"]`)?.scrollIntoView({ block: "nearest" });
  }, [cursor]);

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "j" || e.key === "ArrowDown") { setCursor((c) => Math.min(c + 1, sorted.length - 1)); e.preventDefault(); }
    if (e.key === "k" || e.key === "ArrowUp") { setCursor((c) => Math.max(c - 1, 0)); e.preventDefault(); }
    if (e.key === "Enter" && onOpen && sorted[cursor]) onOpen(sorted[cursor]);
  };

  if (!rows.length) return <div className="px-3 py-6 text-xs text-muted">{empty}</div>;
  return (
    <div className="overflow-auto" tabIndex={0} onKeyDown={onKey} aria-label="Results table">
      <table className="w-full border-collapse text-[12.5px]">
        <thead className="sticky top-0 z-10 bg-panel">
          <tr className="border-b border-line text-left text-[11px] uppercase tracking-wide text-faint">
            {columns.map((c) => {
              const active = sort?.key === c.key;
              return (
                <th key={c.key} style={{ width: c.width }} className={`px-2.5 py-1.5 font-medium ${c.align === "right" ? "text-right" : ""}`}>
                  <button
                    type="button"
                    className={`inline-flex items-center gap-1 hover:text-fg ${active ? "text-accent" : ""}`}
                    onClick={() => setSort({ key: c.key, desc: active ? !sort!.desc : true })}
                  >
                    <Term focusable={false}>{c.label}</Term>
                    {active && <span aria-hidden>{sort!.desc ? "▾" : "▴"}</span>}
                  </button>
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody ref={body}>
          {sorted.map((r, i) => (
            <tr
              key={rowKey(r)}
              data-i={i}
              onClick={() => { setCursor(i); onOpen?.(r); }}
              className={`h-8 cursor-pointer border-b border-line/60 ${i === cursor ? "bg-raised" : "hover:bg-raised/60"}`}
            >
              {columns.map((c) => (
                <td key={c.key} className={`px-2.5 ${c.align === "right" ? "num text-right" : ""}`}>
                  {c.render ? c.render(r) : String(c.value(r) ?? "—")}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
