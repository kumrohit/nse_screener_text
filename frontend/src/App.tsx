import { ErrorBoundary } from "./components/ErrorBoundary";
import { Shell } from "./components/Shell";
import { SymbolDrawer } from "./components/SymbolDrawer";
import { Data } from "./pages/Data";
import { Screens } from "./pages/Screens";
import { Cohorts } from "./pages/Cohorts";
import { Pairs } from "./pages/Pairs";
import { Sizing } from "./pages/Sizing";
import { Today } from "./pages/Today";
import { Watchlist } from "./pages/Watchlist";
import { useApp } from "./state";

export function App() {
  const page = useApp((s) => s.page);
  const drawer = useApp((s) => s.drawer);
  return (
    <Shell>
      <ErrorBoundary resetKey={page} label="page">
        {page === "today" && <Today />}
        {page === "screens" && <Screens />}
        {page === "data" && <Data />}
        {page === "watchlist" && <Watchlist />}
        {page === "sizing" && <Sizing />}
        {page === "pairs" && <Pairs />}
        {page === "cohorts" && <Cohorts />}
      </ErrorBoundary>
      <ErrorBoundary label="chart drawer" resetKey={drawer ?? ""}>
        <SymbolDrawer />
      </ErrorBoundary>
    </Shell>
  );
}
