import { useQuery } from "@tanstack/react-query";
import { fetchStatus } from "../api/client";
import { Badge, ErrorBox, Panel, Spinner } from "../components/ui";

function Row({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[200px_1fr] gap-3 border-b border-line/60 px-3 py-2 text-[13px] last:border-0">
      <dt className="text-muted">{k}</dt>
      <dd>{children}</dd>
    </div>
  );
}

export function Data() {
  const q = useQuery({ queryKey: ["status"], queryFn: fetchStatus });
  if (q.isLoading) return <Spinner />;
  if (q.error || !q.data) return <ErrorBox error={q.error} />;
  const s = q.data;
  const nse = s.data_version.primary_source === "bhavcopy";
  return (
    <div className="max-w-3xl p-4">
      <h1 className="mb-4 text-lg font-semibold">Data</h1>
      <Panel title="What results are computed from">
        <dl>
          <Row k="Data version"><span className="font-mono">{s.data_version.id}</span></Row>
          <Row k="Latest bar">
            {s.as_of} {s.stale ? <Badge tone="accent">{s.age_days} days old</Badge> : <Badge tone="up">fresh</Badge>}
            <span className="ml-2 text-xs text-faint">stale after {s.max_staleness_days} days</span>
          </Row>
          <Row k="Price source">
            {nse ? "NSE daily files (bhavcopy), adjusted from NSE corporate actions" : "Yahoo Finance"}
            {!nse && (
              <p className="mt-1 text-xs text-accent">
                Yahoo lacks most stocks that have left the index, so past-dated screens and backtests miss them. Add
                <code className="mx-1 font-mono">PRIMARY_SOURCE = "bhavcopy"</code> to data/config_local.toml.
              </p>
            )}
          </Row>
          <Row k="Benchmark">{s.benchmark_label}</Row>
          <Row k="Index membership">
            {s.membership.mode === "point_in_time" ? "Point-in-time: each date uses that day's members" : "Today's list applied to every date"}
            <span className="ml-2 text-xs text-faint">{s.membership.members_today} today · {s.membership.ever_members} ever (with prices)</span>
          </Row>
          <Row k="Config hash"><span className="font-mono">{s.config_hash}</span></Row>
          <Row k="Mode">{s.mode === "demo" ? "Demo data" : "Live"}</Row>
        </dl>
      </Panel>
      <p className="mt-3 text-xs text-faint">
        Run <code className="font-mono">python -m screener.cli update</code> (or the scheduled job) to refresh;
        <code className="ml-1 font-mono">verify</code> checks the stores.
      </p>
    </div>
  );
}
