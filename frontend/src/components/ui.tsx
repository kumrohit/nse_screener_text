import type { ReactNode } from "react";

export function fmt(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return v.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** Signed percent, green/red, always with a sign so colour isn't the only cue. */
export function Pct({ v, digits = 1 }: { v: number | null | undefined; digits?: number }) {
  if (v === null || v === undefined || Number.isNaN(v)) return <span className="text-faint">—</span>;
  const cls = v > 0 ? "text-up" : v < 0 ? "text-down" : "text-muted";
  return (
    <span className={`num ${cls}`}>
      {v > 0 ? "+" : ""}
      {fmt(v, digits)}%
    </span>
  );
}

export function Panel({ title, right, children, className = "" }: {
  title?: ReactNode; right?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={`rounded-md border border-line bg-panel ${className}`}>
      {(title || right) && (
        <header className="flex items-center justify-between gap-3 border-b border-line px-3 py-2">
          <h2 className="truncate text-[13px] font-medium text-fg">{title}</h2>
          <div className="shrink-0 text-xs text-muted">{right}</div>
        </header>
      )}
      {children}
    </section>
  );
}

export function Badge({ children, tone = "muted" }: { children: ReactNode; tone?: "muted" | "accent" | "up" | "down" }) {
  const tones = {
    muted: "border-line text-muted",
    accent: "border-accent/40 text-accent",
    up: "border-up/40 text-up",
    down: "border-down/40 text-down",
  } as const;
  return <span className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[11px] ${tones[tone]}`}>{children}</span>;
}

export function Spinner({ label = "Loading" }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 px-3 py-6 text-xs text-muted" role="status">
      <span className="size-3 animate-spin rounded-full border-2 border-line border-t-accent" />
      {label}…
    </div>
  );
}

export function ErrorBox({ error }: { error: unknown }) {
  const msg = error instanceof Error ? error.message : String(error);
  return <div className="m-3 rounded border border-down/40 bg-down/10 px-3 py-2 text-xs text-down">{msg}</div>;
}

export function Button({ children, onClick, primary, disabled, title }: {
  children: ReactNode; onClick?: () => void; primary?: boolean; disabled?: boolean; title?: string;
}) {
  return (
    <button
      type="button"
      title={title}
      disabled={disabled}
      onClick={onClick}
      className={`rounded px-2.5 py-1 text-xs font-medium transition-colors disabled:opacity-40 ${
        primary ? "bg-accent text-black hover:bg-accent/90" : "border border-line text-fg hover:bg-raised"
      }`}
    >
      {children}
    </button>
  );
}
