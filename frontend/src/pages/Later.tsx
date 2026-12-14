import { Panel } from "../components/ui";

const TEXT = {
  watchlist: ["Watchlist", "Entry price, % since, which conditions still hold, stop and risk from sizing, alerts."],
  sizing: ["Sizing", "Turn matches into orders: capital, risk per trade, sector caps, portfolio heat, Zerodha costs."],
  pairs: ["Pairs", "Formed pairs with stability statistics, spread z-score chart, hedge ratio and half-life."],
} as const;

export function Later({ page }: { page: keyof typeof TEXT }) {
  const [title, what] = TEXT[page];
  return (
    <div className="max-w-2xl p-4">
      <h1 className="mb-4 text-lg font-semibold">{title}</h1>
      <Panel>
        <div className="px-4 py-5 text-sm">
          <p className="text-fg">{what}</p>
          <p className="mt-2 text-muted">
            This page is being rebuilt. Until then it works in the current interface:
            <a href={page === "sizing" ? "/" : `/${page}`} className="ml-1 text-accent hover:underline">open it there</a>.
          </p>
        </div>
      </Panel>
    </div>
  );
}
