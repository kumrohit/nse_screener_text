import { useSyncExternalStore } from "react";

export type Page = "today" | "screens" | "watchlist" | "sizing" | "pairs" | "cohorts" | "data";
export const PAGES: Page[] = ["today", "screens", "watchlist", "sizing", "pairs", "cohorts", "data"];

interface AppState {
  page: Page;
  /** null = latest; else YYYY-MM-DD, replayed on every page */
  asOf: string | null;
  drawer: string | null;
  /** the screen the drawer was opened from (used by "Watch") */
  drawerSpec: { spec: Record<string, unknown>; name: string } | null;
  /** spec hashes pinned to Today; null = use your most-run screens */
  pinned: string[] | null;
  /** a spec handed from Today/presets to the Screens editor */
  openSpec: { spec: Record<string, unknown>; name: string } | null;
  /** symbols handed to the Sizing page (from the drawer) */
  sizeSymbols: string[] | null;
}

const PIN_KEY = "nse.pinned.v1";

function readPinned(): string[] | null {
  try {
    const v = localStorage.getItem(PIN_KEY);
    return v ? (JSON.parse(v) as string[]) : null;
  } catch {
    return null;
  }
}

function pageFromHash(): Page {
  const h = window.location.hash.replace(/^#\/?/, "") as Page;
  return PAGES.includes(h) ? h : "today";
}

let state: AppState = {
  page: pageFromHash(),
  asOf: null,
  drawer: null,
  drawerSpec: null,
  pinned: readPinned(),
  openSpec: null,
  sizeSymbols: null,
};
const listeners = new Set<() => void>();

function set(patch: Partial<AppState>) {
  state = { ...state, ...patch };
  listeners.forEach((l) => l());
}

window.addEventListener("hashchange", () => set({ page: pageFromHash() }));

export const actions = {
  go(page: Page) {
    window.location.hash = `/${page}`;
  },
  setAsOf(asOf: string | null) {
    set({ asOf });
  },
  openSymbol(symbol: string | null, from?: { spec: Record<string, unknown>; name: string } | null) {
    set({ drawer: symbol, drawerSpec: symbol ? from ?? null : null });
  },
  setPinned(pinned: string[] | null) {
    try {
      if (pinned) localStorage.setItem(PIN_KEY, JSON.stringify(pinned));
      else localStorage.removeItem(PIN_KEY);
    } catch {
      /* storage unavailable: keep it in memory */
    }
    set({ pinned });
  },
  sizeSymbols(symbols: string[]) {
    set({ sizeSymbols: symbols, drawer: null });
    window.location.hash = "/sizing";
  },
  editSpec(spec: Record<string, unknown>, name: string) {
    set({ openSpec: { spec, name } });
    window.location.hash = "/screens";
  },
};

export function useApp<T>(select: (s: AppState) => T): T {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => select(state),
  );
}
