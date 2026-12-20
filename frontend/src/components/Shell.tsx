import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { activateUniverse, fetchStatus, fetchUniverses } from "../api/client";
import { actions, useApp, type Page } from "../state";

const ICONS: Record<Page, ReactNode> = {
  today: <path d="M3 10.5 12 3l9 7.5V21H3z M9 21v-6h6v6" />,
  screens: <path d="M3 5h18M6 12h12M10 19h4" />,
  watchlist: <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z" />,
  sizing: <path d="M4 20V10M10 20V4M16 20v-7M22 20H2" />,
  pairs: <path d="M7 7h10M7 7l3-3M7 7l3 3M17 17H7M17 17l-3-3M17 17l-3 3" />,
  cohorts: <path d="M12 3 3 8l9 5 9-5-9-5zM3 13l9 5 9-5M3 17.5l9 5 9-5" />,
  data: <path d="M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zm0 0v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3" />,
};
const LABELS: Record<Page, string> = {
  today: "Today", screens: "Screens", watchlist: "Watchlist", sizing: "Sizing", pairs: "Pairs", cohorts: "Cohorts", data: "Data",
};

function Icon({ page }: { page: Page }) {
  return (
    <svg viewBox="0 0 24 24" className="size-[18px]" fill="none" stroke="currentColor" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      {ICONS[page]}
    </svg>
  );
}

function Rail() {
  const page = useApp((s) => s.page);
  return (
    <nav className="flex w-[68px] shrink-0 flex-col items-center gap-1 border-r border-line bg-panel py-3" aria-label="Sections">
      <div className="mb-3 grid size-8 place-items-center rounded bg-accent text-[11px] font-bold text-black">N5</div>
      {(Object.keys(LABELS) as Page[]).map((p) => (
        <button
          key={p}
          type="button"
          onClick={() => actions.go(p)}
          aria-current={page === p ? "page" : undefined}
          className={`flex w-14 flex-col items-center gap-0.5 rounded py-1.5 text-[10px] ${
            page === p ? "bg-raised text-accent" : "text-muted hover:bg-raised/60 hover:text-fg"
          }`}
        >
          <Icon page={p} />
          {LABELS[p]}
        </button>
      ))}
    </nav>
  );
}

function Freshness() {
  const q = useQuery({ queryKey: ["status"], queryFn: fetchStatus, refetchInterval: 60_000 });
  if (q.isLoading) return <span className="text-xs text-muted">Loading data…</span>;
  if (q.error || !q.data) return <span className="text-xs text-down">API unreachable</span>;
  const s = q.data;
  const tone = s.stale ? "border-accent/50 text-accent" : "border-up/40 text-up";
  return (
    <button
      type="button"
      onClick={() => actions.go("data")}
      title={`Data version ${s.data_version.id} · ${s.data_version.primary_source === "bhavcopy" ? "NSE prices" : "Yahoo prices"} · benchmark ${s.benchmark_label}`}
      className={`flex items-center gap-1.5 rounded border px-2 py-0.5 text-xs ${tone}`}
    >
      <span className="size-1.5 rounded-full bg-current" />
      Data {s.as_of}
      {s.stale ? ` · ${s.age_days}d old` : ""}
      {s.mode === "demo" ? " · demo" : ""}
    </button>
  );
}

function AsOfPicker() {
  const asOf = useApp((s) => s.asOf);
  return (
    <div className="flex items-center gap-1.5 text-xs">
      <label htmlFor="asof" className="text-muted">As of</label>
      <input
        id="asof"
        type="date"
        value={asOf ?? ""}
        max={new Date().toISOString().slice(0, 10)}
        onChange={(e) => actions.setAsOf(e.target.value || null)}
        className="rounded border border-line bg-bg px-1.5 py-0.5 text-fg [color-scheme:dark]"
      />
      {asOf ? (
        <button type="button" onClick={() => actions.setAsOf(null)} className="text-accent hover:underline">
          Back to latest
        </button>
      ) : (
        <span className="text-faint">latest</span>
      )}
    </div>
  );
}

function UniversePicker() {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["universes"], queryFn: fetchUniverses });
  const sw = useMutation({
    mutationFn: (id: string) => activateUniverse(id),
    // every page's numbers change with the universe
    onSuccess: (status) => {
      qc.setQueryData(["status"], status);   // pages see the new universe before refetching
      void qc.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "status" });
    },
  });
  const active = list.data?.find((u) => u.active);
  return (
    <label className="flex items-center gap-1.5 text-[11px] text-muted">
      <span className="sr-only">Universe</span>
      <select
        value={active?.id ?? ""}
        disabled={sw.isPending || !list.data}
        onChange={(e) => sw.mutate(e.target.value)}
        className="rounded border border-line bg-bg px-1.5 py-0.5 text-[11px] font-medium text-fg outline-none focus:border-accent"
        title="Which stocks every page screens, sizes and charts"
      >
        {(list.data ?? []).map((u) => (
          <option key={u.id} value={u.id} disabled={!u.available && !u.active}>
            {u.name}{u.available || u.active ? "" : " (no data: backfill first)"}
          </option>
        ))}
      </select>
      {sw.isPending && <span className="text-accent">loading{active?.id === "nse_full" || sw.variables === "nse_full" ? " (NSE Full takes a while)" : ""}…</span>}
      {sw.error && <span className="text-down" title={String((sw.error as Error).message)}>couldn't switch</span>}
    </label>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const asOf = useApp((s) => s.asOf);
  const { data: status } = useQuery({ queryKey: ["status"], queryFn: fetchStatus });
  return (
    <div className="flex h-full">
      <Rail />
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-11 shrink-0 items-center gap-4 border-b border-line px-4">
          <UniversePicker />
          <AsOfPicker />
          <div className="ml-auto flex items-center gap-3">
            <Freshness />
          </div>
        </header>
        {asOf && (
          <div className="border-b border-accent/30 bg-accent/10 px-4 py-1 text-xs text-accent">
            Replaying {asOf}: every page shows what was knowable on that day{status?.features.point_in_time ? ", among that day's index members" : ""}.
          </div>
        )}
        <main className="min-h-0 flex-1 overflow-auto">{children}</main>
      </div>
    </div>
  );
}
