import { Shell } from "./components/Shell";
import { SymbolDrawer } from "./components/SymbolDrawer";
import { Data } from "./pages/Data";
import { Screens } from "./pages/Screens";
import { Pairs } from "./pages/Pairs";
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
      {page === "pairs" && <Pairs />}
      <SymbolDrawer />
    </Shell>
  );
}
