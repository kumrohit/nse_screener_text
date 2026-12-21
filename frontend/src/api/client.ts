import createClient from "openapi-fetch";
import type { components, paths } from "./schema";

export const api = createClient<paths>({ baseUrl: "" });

export type Schemas = components["schemas"];
export type Status = Schemas["StatusOut"];
export type RunOut = Schemas["RunOut"];
export type MatchRow = Schemas["MatchRow"];
export type Preset = Schemas["PresetOut"];
export type Frequent = Schemas["FrequentScreen"];
export type SymbolOut = Schemas["SymbolOut"];
export type ValidateOut = Schemas["ValidateOut"];
export type Spec = Record<string, unknown>;

/** FastAPI errors come back as {detail: string[] | {msg}[]}. */
export function errorText(e: unknown): string {
  if (!e) return "Request failed";
  const d = (e as { detail?: unknown }).detail;
  if (Array.isArray(d))
    return d.map((x) => (typeof x === "string" ? x : (x as { msg?: string }).msg ?? JSON.stringify(x))).join("; ");
  if (typeof d === "string") return d;
  return e instanceof Error ? e.message : "Request failed";
}

async function unwrap<T>(p: Promise<{ data?: T; error?: unknown }>): Promise<T> {
  const { data, error } = await p;
  if (error !== undefined || data === undefined) throw new Error(errorText(error));
  return data;
}

export const fetchStatus = () => unwrap(api.GET("/api/v2/status"));
export const fetchPresets = () => unwrap(api.GET("/api/v2/presets"));
export const fetchFrequent = () =>
  unwrap(api.GET("/api/v2/screens/frequent", { params: { query: { days: 120, limit: 8 } } }));
export const runScreen = (spec: Spec, as_of: string | null, log = false) =>
  unwrap(api.POST("/api/v2/screens/run", { body: { spec, as_of, log } }));
export const validateSpec = (spec: Spec) =>
  unwrap(api.POST("/api/v2/screens/validate", { body: { spec } }));
export const fetchSymbol = (symbol: string, days = 250) =>
  unwrap(api.GET("/api/v2/symbols/{symbol}", { params: { path: { symbol }, query: { days } } }));

export type WatchItem = Schemas["WatchItem"];
export type Watchlist = Schemas["WatchlistOut"];
export const fetchWatchlist = () => unwrap(api.GET("/api/v2/watchlist"));
export const addWatch = (body: { symbol: string; spec?: Spec | null; stop?: number | null; note?: string | null }) =>
  unwrap(api.POST("/api/v2/watchlist", { body }));
export const patchWatch = (id: string, body: { stop?: number | null; note?: string | null }) =>
  unwrap(api.PATCH("/api/v2/watchlist/{item_id}", { params: { path: { item_id: id } }, body }));
export const deleteWatch = (id: string) =>
  unwrap(api.DELETE("/api/v2/watchlist/{item_id}", { params: { path: { item_id: id } } }));

export type SizingIn = Schemas["SizingIn"];
export type SizingOut = Schemas["SizingOut"];
export type Position = Schemas["Position"];
export const runSizing = (body: SizingIn) => unwrap(api.POST("/api/v2/sizing", { body }));

export type PairsOut = Schemas["PairsOut"];
export type PairRow = Schemas["PairRow"];
export type PairDetail = Schemas["PairDetailOut"];
export type PairsQuery = { method: "distance" | "cointegration"; entry_z: number; limit: number; signals_only: boolean };
export const fetchPairs = (q: PairsQuery) => unwrap(api.GET("/api/v2/pairs", { params: { query: q } }));
export const fetchPairDetail = (short: string, long: string, entry_z: number) =>
  unwrap(api.GET("/api/v2/pairs/detail", { params: { query: { short, long, entry_z, days: 500 } } }));
export const pairsCsvUrl = (q: PairsQuery) =>
  `/api/v2/pairs/export.csv?${new URLSearchParams(Object.entries(q).map(([k, v]) => [k, String(v)]))}`;

export type EventItem = Schemas["Event"];
export type UnusualMove = Schemas["UnusualMove"];
export type SymbolEvents = Schemas["SymbolEventsOut"];
export type MoversOut = Schemas["MoversOut"];
export type MoverRow = Schemas["MoverRow"];
export type WatchEvents = Schemas["WatchEventsOut"];
export type IntradayOut = Schemas["IntradayOut"];
export const fetchSymbolEvents = (symbol: string, days = 180) =>
  unwrap(api.GET("/api/v2/symbols/{symbol}/events", { params: { path: { symbol }, query: { days } } }));
export const fetchMovers = (as_of: string | null, watchlist_only = false) =>
  unwrap(api.GET("/api/v2/events/movers", { params: { query: { as_of: as_of ?? undefined, limit: 15, watchlist_only } } }));
export const fetchWatchEvents = () => unwrap(api.GET("/api/v2/events/watchlist"));
export const fetchIntraday = (symbol: string, interval: string, days: number) =>
  unwrap(api.GET("/api/v2/symbols/{symbol}/intraday", { params: { path: { symbol }, query: { interval, days } } }));

export type CohortItem = Schemas["CohortItem"];
export type TradeMgmt = Schemas["TradeMgmtOut"];
export type StrategyOut = Schemas["StrategyOut"];
export type ScreenTradeMgmt = Schemas["ScreenTradeMgmtOut"];
export type CustomRules = {
  stop_mult?: number; trail?: "chandelier" | "turtle"; trail_mult?: number; channel_exit?: number;
  add_step?: number; max_units?: number; add_size?: "equal" | "halving"; trigger?: "intraday" | "close";
};
export const fetchCohorts = () => unwrap(api.GET("/api/v2/cohorts"));
export const fetchTradeMgmt = (id: string, horizon: number | null, custom: CustomRules | null) =>
  unwrap(api.GET("/api/v2/cohorts/{cohort_id}/trade-management", {
    params: { path: { cohort_id: id }, query: { ...(horizon ? { horizon } : {}), ...(custom ?? {}) } },
  }));
export const fetchScreenTradeMgmt = (spec_hash: string, horizon: number | null, include_replay: boolean) =>
  unwrap(api.GET("/api/v2/cohorts/screen/{spec_hash}/trade-management", {
    params: { path: { spec_hash }, query: { horizon: horizon ?? 20, include_replay } },
  }));

export type Catalog = Schemas["CatalogOut"];
export type ParseOut = Schemas["ParseOut"];
export type BacktestOut = Schemas["BacktestOut"];
export const fetchCatalog = () => unwrap(api.GET("/api/v2/catalog"));
export const parseText = (text: string) => unwrap(api.POST("/api/v2/screens/parse", { body: { text } }));
export const runBacktest = (spec: Spec) => unwrap(api.POST("/api/v2/screens/backtest", { body: { spec, horizons: [5, 20, 60], sensitivity: true } }));
export const createCohort = (spec: Spec, symbols: string[], name: string, as_of: string | null) =>
  unwrap(api.POST("/api/v2/cohorts", { body: { spec, symbols, name, as_of } }));
export type UniverseOut = Schemas["UniverseOut"];
export const fetchUniverses = () => unwrap(api.GET("/api/v2/universes"));
export const activateUniverse = (id: string) => unwrap(api.POST("/api/v2/universes/active", { body: { id } }));
export type NearMissOut = Schemas["NearMissOut"];
export const fetchNearMisses = (spec: Spec, as_of: string | null) =>
  unwrap(api.POST("/api/v2/screens/near-misses", { body: { spec, as_of, limit: 40 } }));
export type Scorecard = Schemas["Scorecard"];
export const fetchScorecards = () => unwrap(api.GET("/api/v2/scorecards"));
export const fetchScorecard = (hash: string) =>
  unwrap(api.GET("/api/v2/scorecards/{spec_hash}", { params: { path: { spec_hash: hash } } }));
export type GlobalOut = Schemas["GlobalOut"];
export const fetchGlobal = (refresh = false) =>
  unwrap(api.GET("/api/v2/markets/global", { params: { query: { refresh } } }));
export type FollowedScreen = Schemas["FollowedScreen"];
export type PicksOut = Schemas["PicksOut"];
export const fetchFollowed = () => unwrap(api.GET("/api/v2/screens/followed"));
export const followScreen = (name: string, spec: Spec) =>
  unwrap(api.POST("/api/v2/screens/followed", { body: { name, spec } }));
export const unfollowScreen = (hash: string) =>
  unwrap(api.DELETE("/api/v2/screens/followed/{spec_hash}", { params: { path: { spec_hash: hash } } }));
export const fetchPicks = (rank: "rel_volume" | "turnover", min_turnover_cr: number, as_of: string | null) =>
  unwrap(api.GET("/api/v2/picks", { params: { query: { n: 5, rank, min_turnover_cr, as_of } } }));
