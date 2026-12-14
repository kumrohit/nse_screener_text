import { Shell } from "./components/Shell";
import { SymbolDrawer } from "./components/SymbolDrawer";
import { Data } from "./pages/Data";
import { Later } from "./pages/Later";
import { Screens } from "./pages/Screens";
import { Sizing } from "./pages/Sizing";
import { Today } from "./pages/Today";
import { Watchlist } from "./pages/Watchlist";
import { useApp } from "./state";

export function App() {
  const page = useApp((s) => s.page);
  return (
    <Shell>
      {page === "today" && <Today />}
      {page === "screens" && <Screens />}
      {page === "data" && <Data />}
      {page === "watchlist" && <Watchlist />}
      {page === "sizing" && <Sizing />}
      {page === "pairs" && <Later page={page} />}
      <SymbolDrawer />
    </Shell>
  );
}
