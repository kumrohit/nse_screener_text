"""API v2 (Phase 2, 2026-12-14) — typed endpoints the React dashboard
is built on. Mounted on the existing FastAPI app under /api/v2, beside
the v1 routes the current UI uses, so the two run side by side until the
new UI reaches parity (the plan's "strangler" approach).

Every response is a pydantic model, so OpenAPI (/openapi.json) is the
contract and the TypeScript client can be generated from it. Every
result carries the data version and config hash it was computed with.
"""
from __future__ import annotations

import math
from typing import Annotated, Any, Literal

import pandas as pd
from fastapi import APIRouter, Query, HTTPException
from pydantic import BaseModel, Field

from . import config, data_version, dsl, evaluator, panel_store, presets, spec, universes

router = APIRouter(prefix="/api/v2", tags=["v2"])


def _state() -> dict:
    from . import webapp            # lazy: webapp imports this module
    return webapp._load_state(webapp._ACTIVE_UNIVERSE)


def _universe_id() -> str:
    from . import webapp
    return webapp._ACTIVE_UNIVERSE


def _num(x) -> float | None:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


# ------------------------------------------------------------------ status
class DataVersion(BaseModel):
    id: str = Field(description="<latest bar date>.<fingerprint>")
    as_of: str | None
    fingerprint: str
    primary_source: Literal["yfinance", "bhavcopy"]
    benchmark: str


class Membership(BaseModel):
    mode: Literal["point_in_time", "current_list"] = Field(
        description="point_in_time: past dates use that day's members")
    members_today: int
    ever_members: int


class Features(BaseModel):
    """What the active universe supports, so pages can explain a gap
    instead of showing an error."""
    pairs: bool = Field(description="pairs need sectors and the F&O list (Nifty 500 only)")
    sectors: bool = Field(description="industry classification exists (not in NSE's raw listing)")
    point_in_time: bool = Field(description="past dates use that day's index members")
    movers: bool = Field(description="stock-specific moves and filings make sense (not for ETFs)")


class StatusOut(BaseModel):
    mode: Literal["live", "demo"]
    universe_id: str
    universe_name: str
    survivorship_note: str
    features: Features
    as_of: str
    stale: bool
    age_days: int | None
    max_staleness_days: int
    data_version: DataVersion
    benchmark_label: str
    membership: Membership
    config_hash: str


@router.get("/status", response_model=StatusOut)
def status() -> StatusOut:
    from . import data_ingest
    st = _state()
    uid = _universe_id()
    pit = st.get("panels_pit", st["panels"])
    point_in_time = any("in_index" in p.columns and not p["in_index"].all()
                        for p in pit.values())
    from . import pairs as pairs_mod
    u = universes.get(uid)
    uni = st["universe"]
    has_sectors = bool(uni is not None and "industry" in uni and uni["industry"].notna().any())
    return StatusOut(
        mode=st["mode"], universe_id=uid, universe_name=u.name,
        survivorship_note=u.survivorship_note,
        features=Features(pairs=uid in pairs_mod.SUPPORTED_UNIVERSES, sectors=has_sectors,
                          point_in_time=point_in_time, movers=uid != "nse_etf"),
        as_of=st["as_of"],
        stale=bool(st.get("stale", False)), age_days=st.get("age_days"),
        max_staleness_days=config.MAX_STALENESS_DAYS,
        data_version=DataVersion(**data_version.current(uid)),
        benchmark_label=data_ingest.benchmark_label(),
        membership=Membership(
            mode="point_in_time" if point_in_time else "current_list",
            members_today=len(panel_store.members_at(pit, "latest")),
            ever_members=len(pit)),
        config_hash=config.config_hash())


# ------------------------------------------------------------------ universes
class UniverseOut(BaseModel):
    id: str
    name: str
    active: bool
    available: bool = Field(description="a price store exists (else the universe needs a backfill)")
    updated: str | None = Field(None, description="date the price store was last written")


class UniverseIn(BaseModel):
    id: str


@router.get("/universes", response_model=list[UniverseOut])
def universes_list() -> list[UniverseOut]:
    import datetime as _dt
    out = []
    for u in universes.UNIVERSES.values():
        store = config.price_store(u.id)
        out.append(UniverseOut(
            id=u.id, name=u.name, active=u.id == _universe_id(), available=store.exists(),
            updated=(_dt.date.fromtimestamp(store.stat().st_mtime).isoformat()
                     if store.exists() else None)))
    return out


@router.post("/universes/active", response_model=StatusOut)
def universe_activate(body: UniverseIn) -> StatusOut:
    """Switch the universe every page reads (process-wide: this is a
    single-user local app). Takes a few seconds the first time, longer
    for NSE Full."""
    from . import webapp
    if body.id not in universes.UNIVERSES:
        raise HTTPException(422, detail=[f"unknown universe {body.id!r}"])
    if not config.price_store(body.id).exists():
        raise HTTPException(409, detail=[
            f"No data for {universes.get(body.id).name} yet: run "
            f"`python -m screener.cli backfill --universe {body.id}` once."])
    webapp.activate_universe(body.id)
    return status()


# ------------------------------------------------------------------ global markets
class GlobalRow(BaseModel):
    ticker: str
    name: str
    group: str
    last: float
    last_date: str
    day_pct: float | None = None
    week_pct: float | None = None
    month_pct: float | None = None
    corr: float | None = Field(None, description="correlation of daily returns with Nifty 50, last year")
    beta: float | None = Field(None, description="Nifty's average % move per 1% move here")
    n: int = 0
    timing: str = Field(description="'same day' or 'next Indian session'")
    is_level: bool = Field(False, description="a yield or volatility level, not a price")


class NiftyRef(BaseModel):
    last: float | None = None
    last_date: str | None = None
    day_pct: float | None = None


class GlobalOut(BaseModel):
    fetched_at: str | None
    error: str | None = None
    nifty: NiftyRef
    rows: list[GlobalRow]


@router.get("/markets/global", response_model=GlobalOut)
def markets_global(refresh: bool = False) -> GlobalOut:
    """US, Asian and European indices, oil, gold, the dollar, US yields
    and volatility: their moves and their measured link to Nifty 50
    (Yahoo Finance, cached for a few hours; indicative)."""
    from . import global_markets
    try:
        snap = global_markets.snapshot(refresh=refresh)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, detail=[f"Couldn't fetch global markets from Yahoo: {exc}"[:300]]) from None
    return GlobalOut(**snap)


# ------------------------------------------------------------------ catalog
class ConditionInfo(BaseModel):
    type: str
    description: str
    json_schema: dict[str, Any]


class CatalogOut(BaseModel):
    conditions: list[ConditionInfo]
    fields_daily: list[str]
    fields_weekly: list[str]
    sectors: list[str]
    cap_tiers: list[str]
    candle_patterns: list[str]
    ops: list[str]
    defaults: dict[str, dict[str, Any]] = Field(
        description="values the engine uses when an optional key is unset")


@router.get("/catalog", response_model=CatalogOut)
def catalog() -> CatalogOut:
    """Everything a condition builder needs, generated from the typed
    spec — the UI, the validator and the LLM prompt share one source."""
    conds = [ConditionInfo(type=t, description=(m.__doc__ or "").strip(),
                           json_schema=m.model_json_schema())
             for t, m in sorted(spec.condition_models().items())]
    return CatalogOut(
        conditions=conds,
        fields_daily=sorted(dsl.KNOWN_FIELDS),
        fields_weekly=sorted(dsl.WEEKLY_FIELDS),
        sectors=sorted(dsl.KNOWN_SECTORS),
        cap_tiers=sorted(dsl.KNOWN_CAP_TIERS),
        candle_patterns=sorted(dsl.CANDLE_PATTERNS),
        ops=sorted(dsl.VALID_OPS),
        defaults=dsl.CANON_DEFAULTS)


@router.get("/schema/screen")
def screen_schema() -> dict:
    """JSON Schema of a screen spec (discriminated union of conditions)."""
    return spec.Screen.model_json_schema()


# ------------------------------------------------------------------ specs
class SpecIn(BaseModel):
    spec: dict[str, Any]


class ValidateOut(BaseModel):
    ok: bool
    errors: list[str] = []
    spec: dict[str, Any] | None = None
    english: str | None = None
    spec_hash: str | None = None


@router.post("/screens/validate", response_model=ValidateOut)
def validate(body: SpecIn) -> ValidateOut:
    try:
        s = spec.parse(body.spec).to_dict()
    except spec.SpecError as exc:
        return ValidateOut(ok=False, errors=exc.messages)
    return ValidateOut(ok=True, spec=s, english=dsl.describe(s),
                       spec_hash=dsl.spec_hash(s))


class ParseIn(BaseModel):
    text: str = Field(min_length=3, max_length=2000)


class ParseOut(BaseModel):
    spec: dict[str, Any]
    english: str
    spec_hash: str
    assumptions: list[str] = Field(
        default_factory=list, description="defaults the model filled in beyond what you said")


@router.post("/screens/parse", response_model=ParseOut,
             responses={503: {"description": "ANTHROPIC_API_KEY not set"}})
def parse_text(body: ParseIn) -> ParseOut:
    """Plain English to a screen, via the LLM. Optional: everything else
    works without an API key (presets, the builder, JSON)."""
    import os

    from . import parser
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise HTTPException(503, detail=[
            "Plain-English parsing needs ANTHROPIC_API_KEY where the server runs. "
            "Use the builder or a preset instead."])
    try:
        raw, assumptions = parser.parse_with_assumptions(body.text)
        s = spec.parse(raw).to_dict()
    except spec.SpecError as exc:
        raise HTTPException(422, detail=exc.messages) from None
    except dsl.DSLValidationError as exc:
        raise HTTPException(422, detail=[str(exc)]) from None
    return ParseOut(spec=s, english=dsl.describe(s), spec_hash=dsl.spec_hash(s),
                    assumptions=list(assumptions or []))


class BacktestIn(BaseModel):
    spec: dict[str, Any]
    horizons: list[int] = Field(default_factory=lambda: [5, 20, 60], min_length=1, max_length=6)
    sensitivity: bool = True


class HorizonStats(BaseModel):
    horizon: int
    count: int
    insufficient: bool
    event_net_mean: float | None = Field(None, description="average return after costs")
    baseline_mean: float | None = Field(None, description="same-date universe average")
    excess_net_mean: float | None = None
    excess_net_median: float | None = None
    hit_rate: float | None = Field(None, description="share of events beating the baseline, net")
    ci_lo: float | None = Field(None, description="bootstrap 5th percentile of the mean excess")
    ci_hi: float | None = Field(None, description="bootstrap 95th percentile")
    worst5_mean: float | None = Field(None, description="average of the worst 5% of events")


class SensitivityCell(BaseModel):
    step: int
    value: float | None
    count: int
    mean_excess_net: float | None


class SensitivityRow(BaseModel):
    condition_index: int
    param: str
    base_value: float | None
    cells: list[SensitivityCell]


class MonthCount(BaseModel):
    month: str
    n: int


class BacktestOut(BaseModel):
    spec_hash: str
    english: str
    n_events: int
    n_symbols: int
    cooldown: int
    cost_pct: float
    horizons: list[HorizonStats]
    timeline: list[MonthCount] = Field(description="events per month")
    sensitivity: list[SensitivityRow]
    survivorship_note: str | None = None
    warnings: list[str] = []
    elapsed_sec: float | None = None


@router.post("/screens/backtest", response_model=BacktestOut)
def backtest(body: BacktestIn) -> BacktestOut:
    """Event study of a screen (the v1 backtest, same method and log):
    every date it fired, entry next open, forward returns net of costs
    against the same-date Nifty 500 average."""
    from fastapi.responses import JSONResponse

    from . import webapp
    try:
        s = spec.parse(body.spec).to_dict()
    except spec.SpecError as exc:
        raise HTTPException(422, detail=exc.messages) from None
    out = webapp.backtest_endpoint(webapp.BacktestIn(
        spec=s, horizons=sorted(set(body.horizons)), sensitivity=body.sensitivity))
    if isinstance(out, JSONResponse):
        import json as _json
        raise HTTPException(out.status_code, detail=[_json.loads(out.body).get("error", "backtest failed")])
    hs = []
    for h, v in sorted(out["horizons"].items(), key=lambda kv: int(kv[0])):
        en, raw = v.get("excess_net") or {}, v.get("raw") or {}
        ci = v.get("bootstrap_ci_excess_net_mean") or {}
        hs.append(HorizonStats(
            horizon=int(h), count=int(v.get("count", 0)), insufficient=bool(v.get("insufficient")),
            event_net_mean=_num(raw.get("event_net_mean")), baseline_mean=_num(raw.get("baseline_mean")),
            excess_net_mean=_num(en.get("mean")), excess_net_median=_num(en.get("median")),
            hit_rate=_num(en.get("hit_rate")), ci_lo=_num(ci.get("lo5")), ci_hi=_num(ci.get("hi95")),
            worst5_mean=_num(en.get("worst5pct_mean"))))
    sens = [SensitivityRow(condition_index=r["condition_index"], param=r["param"],
                           base_value=_num(r.get("base_value")),
                           cells=[SensitivityCell(step=c["step"], value=_num(c.get("value")),
                                                  count=int(c.get("count", 0)),
                                                  mean_excess_net=_num(c.get("mean_excess_net")))
                                  for c in r.get("cells", [])])
            for r in out.get("sensitivity") or [] if isinstance(r.get("base_value"), (int, float))]
    return BacktestOut(
        spec_hash=out["spec_hash"], english=dsl.describe(s), n_events=int(out.get("n_events_total", 0)),
        n_symbols=int(out.get("n_symbols", 0)), cooldown=int(out.get("cooldown", 0)),
        cost_pct=float(out.get("cost_pct", 0)), horizons=hs,
        timeline=[MonthCount(month=m, n=int(n)) for m, n in sorted((out.get("event_timeline") or {}).items())],
        sensitivity=sens,
        survivorship_note=out.get("survivorship_note"), warnings=out.get("warnings") or [],
        elapsed_sec=_num(out.get("elapsed_sec")))


class PresetOut(BaseModel):
    id: str
    name: str
    group: str | None = None
    description: str | None = None
    spec: dict[str, Any]
    english: str
    spec_hash: str
    evidence: dict[str, Any] | None = None


@router.get("/presets", response_model=list[PresetOut])
def list_presets() -> list[PresetOut]:
    return [PresetOut(id=p["id"], name=p["name"], group=p.get("group"),
                      description=p.get("description"), spec=p["spec"],
                      english=dsl.describe(p["spec"]),
                      spec_hash=dsl.spec_hash(p["spec"]),
                      evidence=p.get("evidence"))
            for p in presets.active_presets()
            # sector and cap-tier presets only make sense where those exist
            if not p.get("universes") or _universe_id() in p["universes"]]


# ------------------------------------------------------------------ run
class RunIn(BaseModel):
    spec: dict[str, Any]
    as_of: str | None = Field(None, description="YYYY-MM-DD or latest")
    log: bool = Field(False, description=(
        "append to data/screen_log.jsonl (the replay trail, and what 'your most-run "
        "screens' counts). True for a screen you run on purpose; the Today page's "
        "automatic refreshes and the bot's digest leave it off"))


class MatchRow(BaseModel):
    symbol: str
    name: str | None = None
    industry: str | None = None
    close: float | None = None
    pct_vs_ema50: float | None = None
    rsi: float | None = None
    vol_ratio: float | None = None
    ret_1m_pct: float | None = None
    ret_3m_pct: float | None = None
    pct_from_52w_high: float | None = None


class RunOut(BaseModel):
    as_of: str = Field(description="the trading day the screen read")
    english: str
    spec_hash: str
    universe_size: int = Field(description="index members on that day")
    n_matches: int
    matches: list[MatchRow]
    data_version: str
    config_hash: str
    sort: str = "ret_3m_pct (descending)"


@router.post("/screens/run", response_model=RunOut)
def run(body: RunIn) -> RunOut:
    try:
        s = spec.parse(body.spec).to_dict()
    except spec.SpecError as exc:
        raise HTTPException(422, detail=exc.messages) from None
    as_of = body.as_of or s.get("as_of") or "latest"
    s["as_of"] = as_of
    st = _state()
    uid = _universe_id()
    panels = panel_store.members_at(st.get("panels_pit", st["panels"]), as_of)
    if not panels:
        raise HTTPException(422, detail=[f"no trading data on or before {as_of}"])
    day = max(p.index[-1] for p in panels.values()) if as_of == "latest" \
        else max(p.index[p.index <= pd.Timestamp(as_of)][-1]
                 for p in panels.values())
    try:
        res = evaluator.run_screen(
            panels, s, universe=st["universe"],
            min_turnover_cr=config.liquidity_gate_cr(uid),
            benchmark=st["benchmark"])
    except RuntimeError as exc:          # e.g. benchmark missing
        raise HTTPException(422, detail=[str(exc)]) from None
    rows = [MatchRow(**{k: (_num(v) if k not in ("symbol", "name", "industry")
                            else (None if pd.isna(v) else str(v)))
                        for k, v in r.items() if k in MatchRow.model_fields})
            for r in res.to_dict("records")]
    if body.log:
        from . import webapp
        webapp._log_run(s, str(pd.Timestamp(day).date()),
                        {"matched": len(rows), "evaluated": len(panels)},
                        [{"symbol": r.symbol} for r in rows], dsl.spec_hash(s), uid)
    return RunOut(as_of=str(pd.Timestamp(day).date()),
                  english=dsl.describe(s), spec_hash=dsl.spec_hash(s),
                  universe_size=len(panels), n_matches=len(rows),
                  matches=rows, data_version=data_version.current_id(uid),
                  config_hash=config.config_hash())


# ------------------------------------------------------------------ followed screens
class FollowedScreen(BaseModel):
    name: str
    spec: dict[str, Any]
    spec_hash: str
    english: str


class FollowIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    spec: dict[str, Any]


def _followed_raw() -> list[dict]:
    from . import notify
    return list(notify.load_settings().get("screens") or [])


def _followed_out(rows: list[dict]) -> list[FollowedScreen]:
    return [FollowedScreen(name=r["name"], spec=r["spec"], spec_hash=r["spec_hash"],
                           english=dsl.describe(r["spec"])) for r in rows]


def _clean_spec(raw: dict) -> dict:
    try:
        s = spec.parse(raw).to_dict()
    except spec.SpecError as exc:
        raise HTTPException(422, detail=exc.messages) from None
    s.pop("as_of", None)                  # a followed screen always runs on the latest day
    return s


@router.get("/screens/followed", response_model=list[FollowedScreen])
def followed_list() -> list[FollowedScreen]:
    """Screens you follow: shown on Today, used for the bot's alerts and
    weekly tracking, and for the shortlist (stored in
    data/notify/settings.json, so the dashboard and the bot share it)."""
    return _followed_out(_followed_raw())


@router.post("/screens/followed", response_model=list[FollowedScreen])
def followed_add(body: FollowIn) -> list[FollowedScreen]:
    from . import notify
    s = _clean_spec(body.spec)
    h = dsl.spec_hash(s)
    st = notify.load_settings()
    rows = [r for r in st.get("screens") or [] if r.get("spec_hash") != h]
    rows.append({"name": notify.short_name(body.name), "spec": s, "spec_hash": h})
    st["screens"] = rows
    notify.save_settings(st)
    return _followed_out(rows)


@router.delete("/screens/followed/{spec_hash}", response_model=list[FollowedScreen])
def followed_remove(spec_hash: str) -> list[FollowedScreen]:
    from . import notify
    st = notify.load_settings()
    rows = [r for r in st.get("screens") or [] if r.get("spec_hash") != spec_hash]
    st["screens"] = rows
    notify.save_settings(st)
    return _followed_out(rows)


# ------------------------------------------------------------------ shortlist
class PickScreen(BaseModel):
    name: str
    spec_hash: str
    source: Literal["followed", "most_run"]
    n_matches: int
    error: str | None = None


class Pick(BaseModel):
    symbol: str
    name: str | None = None
    industry: str | None = None
    close: float | None = None
    day_pct: float | None = None
    vol_ratio: float | None = Field(None, description="volume / average of the previous 20 sessions")
    turnover_cr: float | None = Field(None, description="value traded on the day, ₹ crore")
    avg_turnover_cr: float | None = Field(None, description="median daily value traded, last 20 sessions")
    atr_pct: float | None = None
    stop: float | None = Field(None, description="close minus 2 ATR(20): where 1R sits")
    screens: list[str] = Field(description="which of your screens it matched")


class PicksOut(BaseModel):
    as_of: str
    rank: Literal["rel_volume", "turnover"]
    min_turnover_cr: float
    screens: list[PickScreen]
    considered: int = Field(description="distinct matches across those screens, before the liquidity floor")
    picks: list[Pick]
    note: str


@router.get("/picks", response_model=PicksOut)
def picks(n: Annotated[int, Query(ge=1, le=25)] = 5,
          rank: Literal["rel_volume", "turnover"] = "rel_volume",
          min_turnover_cr: Annotated[float, Query(ge=0)] = 5.0,
          as_of: str | None = None) -> PicksOut:
    """A volume-ranked shortlist from the latest close: every stock matched
    by a screen you follow or one of your three most-run screens, above a
    liquidity floor, ranked by relative volume (volume against its own
    20-session average: unusual interest) or by value traded. Not a
    backtested signal; see the note."""
    from . import trade_mgmt
    st = _state()
    panels_all = st.get("panels_all", st["panels"])
    uni = st["universe"].set_index("symbol") if st["universe"] is not None else None
    chosen: list[tuple[dict, str]] = [(r, "followed") for r in _followed_raw()]
    seen = {r["spec_hash"] for r, _ in chosen}
    for f in frequent(days=120, limit=3):
        if f.spec_hash not in seen:
            chosen.append(({"name": f.name, "spec": f.spec, "spec_hash": f.spec_hash}, "most_run"))
            seen.add(f.spec_hash)
    by_sym: dict[str, list[str]] = {}
    out_screens, day = [], None
    for r, src in chosen:
        name = r["name"].removeprefix("Screening for:").strip()
        try:
            res = run(RunIn(spec=r["spec"], as_of=as_of))
            day = day or res.as_of
            out_screens.append(PickScreen(name=name, spec_hash=r["spec_hash"], source=src,
                                          n_matches=res.n_matches))
            for m in res.matches:
                by_sym.setdefault(m.symbol, []).append(name)
        except HTTPException as exc:
            out_screens.append(PickScreen(name=name, spec_hash=r["spec_hash"], source=src, n_matches=0,
                                          error="; ".join(map(str, exc.detail))[:200]))
    rows = []
    for sym, names in by_sym.items():
        p = panels_all.get(sym)
        if p is None or p.empty:
            continue
        if day is not None:
            p = p.loc[:pd.Timestamp(day)]
        if len(p) < 21:
            continue
        last = p.iloc[-1]
        avg_to = _num(p["turnover_cr"].iloc[-20:].median()) if "turnover_cr" in p else None
        if avg_to is not None and avg_to < min_turnover_cr:
            continue
        atr = trade_mgmt.wilder_atr(p, 20).iloc[-1]
        meta = uni.loc[sym] if uni is not None and sym in uni.index else None
        rows.append(Pick(
            symbol=sym, name=None if meta is None else _text(meta.get("name")),
            industry=None if meta is None else _text(meta.get("industry")),
            close=_num(last["close"]), day_pct=_num(100 * (last["close"] / p["close"].iloc[-2] - 1)),
            vol_ratio=_num(last.get("vol_ratio")), turnover_cr=_num(last.get("turnover_cr")),
            avg_turnover_cr=avg_to, atr_pct=_num(last.get("atr_pct")),
            stop=_num(last["close"] - 2 * atr) if pd.notna(atr) else None, screens=names))
    key = (lambda x: (x.vol_ratio or 0, len(x.screens))) if rank == "rel_volume" \
        else (lambda x: (x.turnover_cr or 0, len(x.screens)))
    rows.sort(key=key, reverse=True)
    return PicksOut(
        as_of=day or str(st["as_of"]), rank=rank, min_turnover_cr=min_turnover_cr, screens=out_screens,
        considered=len(by_sym), picks=rows[:n],
        note=("From the latest close, for the next session. High relative volume marks unusual interest, "
              "not direction, and this ranking hasn't been backtested: size every position from its stop "
              "and treat the list as candidates to check, not signals."))


class NearMissIn(BaseModel):
    spec: dict[str, Any]
    as_of: str | None = None
    limit: int = Field(30, ge=1, le=200)


class NearMiss(BaseModel):
    symbol: str
    name: str | None = None
    industry: str | None = None
    close: float | None = None
    ret_3m_pct: float | None = None
    failed_index: int = Field(description="which condition failed (0-based)")
    failed: str = Field(description="that condition in English")
    evidence: str = Field(description="what the stock showed instead")


class BlockerCount(BaseModel):
    index: int
    condition: str
    n: int


class NearMissOut(BaseModel):
    as_of: str
    n: int
    blockers: list[BlockerCount] = Field(description="how many near misses each condition stopped")
    near_misses: list[NearMiss]
    note: str | None = None


@router.post("/screens/near-misses", response_model=NearMissOut)
def near_misses(body: NearMissIn) -> NearMissOut:
    """Stocks that fail exactly one condition of an all-of (AND) screen,
    with the condition and the value that missed: where the filter's edge
    is, and which condition does most of the cutting. Same universe,
    liquidity gate and as-of rules as a run."""
    from . import evaluator, explain
    try:
        s = spec.parse(body.spec).to_dict()
    except spec.SpecError as exc:
        raise HTTPException(422, detail=exc.messages) from None
    as_of = body.as_of or s.get("as_of") or "latest"
    s["as_of"] = as_of
    conds = s.get("conditions", [])
    st = _state()
    uid = _universe_id()
    panels = panel_store.members_at(st.get("panels_pit", st["panels"]), as_of)
    day = max((p.index[-1] for p in panels.values()), default=None)
    if s.get("logic", "AND") != "AND" or len(conds) < 2:
        return NearMissOut(as_of=str(pd.Timestamp(day).date()) if day is not None else as_of,
                           n=0, blockers=[], near_misses=[],
                           note="Near misses apply to screens that need all of two or more conditions.")
    sec, cap, cs, br = evaluator._cross_sectional_context(s, panels, st["universe"], as_of)
    gate = config.liquidity_gate_cr(uid)
    uni = st["universe"].set_index("symbol") if st["universe"] is not None else None
    found: list[NearMiss] = []
    for sym, panel in panels.items():
        i = evaluator._row_at(panel, as_of)
        if i is None or i < 0:
            continue
        turnover = panel["turnover_cr"].iloc[max(0, i - 19): i + 1].median()
        if st["mode"] == "live" and pd.notna(turnover) and turnover < gate:
            continue
        ev = explain.explain_symbol(panel, s, as_of, benchmark=st["benchmark"], symbol=sym,
                                    sector_by_symbol=sec, cross_section=cs, breadth=br,
                                    cap_tier_by_symbol=cap)
        failed = [k for k, e in enumerate(ev) if not e["passed"]]
        if len(failed) != 1:
            continue
        k = failed[0]
        last = panel.iloc[i]
        meta = uni.loc[sym] if uni is not None and sym in uni.index else None
        r3 = panel["close"].iloc[i] / panel["close"].iloc[i - 63] - 1 if i >= 63 else None
        found.append(NearMiss(
            symbol=sym, name=None if meta is None else _text(meta.get("name")),
            industry=None if meta is None else _text(meta.get("industry")),
            close=_num(last["close"]), ret_3m_pct=_num(100 * r3) if r3 is not None else None,
            failed_index=k, failed=ev[k]["description"], evidence=ev[k]["evidence"]))
    counts: dict[int, int] = {}
    for m in found:
        counts[m.failed_index] = counts.get(m.failed_index, 0) + 1
    blockers = [BlockerCount(index=k, condition=next(m.failed for m in found if m.failed_index == k), n=n)
                for k, n in sorted(counts.items(), key=lambda kv: -kv[1])]
    found.sort(key=lambda m: (m.ret_3m_pct is None, -(m.ret_3m_pct or 0)))
    return NearMissOut(as_of=str(pd.Timestamp(day).date()) if day is not None else as_of,
                       n=len(found), blockers=blockers, near_misses=found[:body.limit])


# ------------------------------------------------------------------ symbol
class Bar(BaseModel):
    t: str
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    v: float | None = None


class LinePoint(BaseModel):
    t: str
    v: float


class SymbolOut(BaseModel):
    symbol: str
    name: str | None = None
    industry: str | None = None
    in_index_today: bool
    last: dict[str, float | None]
    bars: list[Bar]
    ema_20: list[LinePoint]
    ema_50: list[LinePoint]
    sma_200: list[LinePoint]
    support: float | None = None
    resistance: float | None = None
    data_version: str


_LAST_FIELDS = ("close", "rsi", "atr_pct", "vol_ratio", "roc_21", "roc_63",
                "pct_from_52w_high", "turnover_cr", "delivery_pct", "adx")


@router.get("/symbols/{symbol}", response_model=SymbolOut)
def symbol_detail(symbol: str, days: int = 250) -> SymbolOut:
    """Bars, moving averages and the nearest support/resistance for the
    symbol drawer (last `days` bars, 20..1500)."""
    from . import sr
    st = _state()
    panel = st.get("panels_all", st["panels"]).get(symbol.upper())
    if panel is None or panel.empty:
        raise HTTPException(404, detail=[f"no data for {symbol!r}"])
    days = max(20, min(int(days), 1500))
    p = panel.iloc[-days:]
    sup, res = sr.nearest_levels(panel, len(panel) - 1)

    def line(col):
        if col not in p.columns:
            return []
        s = p[col].dropna()
        return [LinePoint(t=str(d.date()), v=round(float(v), 2))
                for d, v in s.items()]

    bars = [Bar(t=str(d.date()), o=round(float(r.open), 2),
                h=round(float(r.high), 2), l=round(float(r.low), 2),
                c=round(float(r.close), 2), v=_num(r.volume))
            for d, r in p.iterrows()
            if not any(pd.isna(x) for x in (r.open, r.high, r.low, r.close))]
    uni = st["universe"]
    row = uni[uni["symbol"] == symbol.upper()] if uni is not None else None
    meta = row.iloc[0].to_dict() if row is not None and len(row) else {}
    last = panel.iloc[-1]
    return SymbolOut(
        symbol=symbol.upper(), name=_text(meta.get("name")),
        industry=_text(meta.get("industry")),
        in_index_today=bool(last.get("in_index", True)),
        last={k: _num(last.get(k)) for k in _LAST_FIELDS},
        bars=bars, ema_20=line("ema_20"), ema_50=line("ema_50"),
        sma_200=line("sma_200"),
        support=_num(sup), resistance=_num(res),
        data_version=data_version.current_id(_universe_id()))


# ------------------------------------------------------------------ frequent
class FrequentScreen(BaseModel):
    spec_hash: str
    name: str = Field(description="preset name if it is one, else English")
    preset_id: str | None = None
    spec: dict[str, Any]
    english: str
    runs: int
    last_run: str


@router.get("/screens/frequent", response_model=list[FrequentScreen])
def frequent(days: int = 90, limit: int = 8) -> list[FrequentScreen]:
    """The screens you run most (screen log, last `days` days) — the
    Today page's default pinned screens."""
    import datetime as _dt
    import json as _json
    from . import webapp
    cutoff = (_dt.datetime.now() - _dt.timedelta(days=days)).isoformat()
    by_hash: dict[str, dict] = {}
    path = webapp.LOG_FILE
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                e = _json.loads(line)
            except ValueError:
                continue
            s, ts = e.get("spec"), e.get("ts", "")
            if not isinstance(s, dict) or ts < cutoff:
                continue
            try:
                s = spec.parse({k: v for k, v in s.items()
                                if k != "as_of"}).to_dict()
            except spec.SpecError:
                continue
            h = dsl.spec_hash(s)
            rec = by_hash.setdefault(h, {"spec": s, "runs": 0, "last": ts})
            rec["runs"] += 1
            rec["last"] = max(rec["last"], ts)
    named = {dsl.spec_hash(p["spec"]): p for p in presets.active_presets()}
    out = []
    for h, r in sorted(by_hash.items(), key=lambda kv: -kv[1]["runs"])[:limit]:
        p = named.get(h)
        eng = dsl.describe(r["spec"])
        out.append(FrequentScreen(spec_hash=h, name=p["name"] if p else eng,
                                  preset_id=p["id"] if p else None,
                                  spec=r["spec"], english=eng, runs=r["runs"],
                                  last_run=r["last"]))
    return out


# ------------------------------------------------------------------ watchlist
# Same file and line format as v1 (webapp.WATCHLIST_FILE), so both UIs see
# one watchlist. v2 adds optional `stop` and `note`; an entry added from
# the chart drawer has spec = None (no screen to re-check).
class ConditionState(BaseModel):
    english: str
    holds: bool | None


class WatchItem(BaseModel):
    id: str
    symbol: str
    name: str | None = None
    industry: str | None = None
    tagged_date: str
    days_held: int = Field(description="trading days since the tag")
    close_at_tag: float
    close: float | None = None
    last_bar: str | None = None
    day_pct: float | None = Field(None, description="change on the last bar, %")
    move_pct: float | None = None
    bench_move_pct: float | None = None
    excess_pct: float | None = Field(None, description="move minus benchmark")
    worst_pct: float | None = Field(None, description="lowest low since tag")
    best_pct: float | None = Field(None, description="highest high since tag")
    stop: float | None = None
    to_stop_pct: float | None = Field(None, description="close to stop, % (negative = stop hit)")
    stop_hit: bool = False
    note: str | None = None
    screen: str | None = Field(None, description="English of the tagging screen")
    spec_hash: str | None = None
    still_holds: bool | None = None
    conditions: list[ConditionState] = []
    in_index_today: bool = True
    universe_id: str = Field(universes.DEFAULT_UNIVERSE, description="universe it was tagged in")


class WatchlistOut(BaseModel):
    items: list[WatchItem]
    benchmark_label: str
    data_version: str


class WatchAddIn(BaseModel):
    symbol: str
    spec: dict[str, Any] | None = None
    as_of: str | None = None
    stop: float | None = Field(None, gt=0)
    note: str | None = Field(None, max_length=500)


class WatchPatchIn(BaseModel):
    stop: float | None = Field(None, ge=0, description="0 clears the stop")
    note: str | None = Field(None, max_length=500)


def _wl_path():
    from . import webapp
    return webapp.WATCHLIST_FILE


def _wl_read() -> list[dict]:
    import json as _json
    p = _wl_path()
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        try:
            out.append(_json.loads(line))
        except ValueError:
            continue
    return out


def _wl_write(entries: list[dict]) -> None:
    """Whole-file rewrite, atomically (temp file + replace)."""
    from . import storage
    storage.write_jsonl_atomic(_wl_path(), entries)


def _bench_move(bench, start, end) -> float | None:
    if bench is None or len(bench) == 0:
        return None
    b = bench.sort_index()
    a = b.loc[:start]
    z = b.loc[:end]
    if not len(a) or not len(z) or not a.iloc[-1]:
        return None
    return round(100 * (float(z.iloc[-1]) / float(a.iloc[-1]) - 1), 2)


def _text(v) -> str | None:
    """Universe metadata as text: NSE Full and the ETF list have no
    industry (NaN), which must come out as null, not crash or read 'nan'."""
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return str(v)


def _enrich(entry: dict, st: dict) -> WatchItem:
    from . import data_ingest  # noqa: F401  (benchmark already in state)
    sym = entry["symbol"]
    panel = st.get("panels_all", st["panels"]).get(sym)
    uni = st["universe"]
    meta = {}
    if uni is not None:
        row = uni[uni["symbol"] == sym]
        meta = row.iloc[0].to_dict() if len(row) else {}
    spec_d = entry.get("spec") or None
    item = dict(id=entry["id"], symbol=sym, name=_text(meta.get("name")),
                industry=_text(meta.get("industry")),
                tagged_date=entry["tagged_date"], days_held=0,
                close_at_tag=entry["close_at_tag"],
                stop=entry.get("stop"), note=entry.get("note"),
                spec_hash=entry.get("spec_hash"),
                screen=dsl.describe(spec_d) if spec_d else None,
                universe_id=entry.get("universe_id") or universes.DEFAULT_UNIVERSE)
    if panel is None or panel.empty:
        return WatchItem(**item, in_index_today=False)
    tag = pd.Timestamp(entry["tagged_date"])
    after = panel.loc[panel.index > tag]
    last = panel.iloc[-1]
    close = float(last["close"])
    base = float(entry["close_at_tag"])
    item.update(
        close=round(close, 2), last_bar=str(panel.index[-1].date()),
        days_held=int(len(after)),
        move_pct=round(100 * (close / base - 1), 2),
        in_index_today=bool(last.get("in_index", True)))
    if len(panel) > 1 and float(panel["close"].iloc[-2]):
        item["day_pct"] = round(100 * (close / float(panel["close"].iloc[-2]) - 1), 2)
    if len(after):
        item["worst_pct"] = round(100 * (float(after["low"].min()) / base - 1), 2)
        item["best_pct"] = round(100 * (float(after["high"].max()) / base - 1), 2)
    bm = _bench_move(st["benchmark"], tag, panel.index[-1])
    if bm is not None:
        item["bench_move_pct"] = bm
        item["excess_pct"] = round(item["move_pct"] - bm, 2)
    stop = entry.get("stop")
    if stop:
        item["to_stop_pct"] = round(100 * (close / float(stop) - 1), 2)
        item["stop_hit"] = bool(len(after) and float(after["low"].min()) <= float(stop))
    if spec_d:
        fresh = {**spec_d, "as_of": "latest"}
        try:
            ctx = evaluator._cross_sectional_context(
                fresh, st["panels"], st["universe"], "latest")
            sector, cap, xs, breadth = ctx

            def holds(spec):
                return bool(evaluator.evaluate_symbol(
                    panel, spec, "latest", benchmark=st["benchmark"],
                    symbol=sym, sector_by_symbol=sector,
                    cap_tier_by_symbol=cap, cross_section=xs,
                    breadth=breadth))
            item["still_holds"] = holds(fresh)
            item["conditions"] = [
                ConditionState(english=dsl.describe_condition(c),
                               holds=holds({"logic": "AND", "conditions": [c],
                                            "as_of": "latest"}))
                for c in spec_d.get("conditions", [])]
        except Exception:  # noqa: BLE001 — a stale spec must not hide the row
            item["still_holds"] = None
    return WatchItem(**item)


@router.get("/watchlist", response_model=WatchlistOut)
def watchlist() -> WatchlistOut:
    from . import data_ingest
    st = _state()
    items = [_enrich(e, st) for e in _wl_read()]
    items.sort(key=lambda i: i.tagged_date, reverse=True)
    return WatchlistOut(items=items,
                        benchmark_label=data_ingest.benchmark_label(),
                        data_version=data_version.current_id(_universe_id()))


@router.post("/watchlist", response_model=WatchItem)
def watchlist_add(body: WatchAddIn) -> WatchItem:
    import datetime as _dt
    import uuid as _uuid
    st = _state()
    sym = body.symbol.strip().upper()
    panel = st.get("panels_all", st["panels"]).get(sym)
    if panel is None or panel.empty:
        raise HTTPException(404, detail=[f"no data for {sym!r}"])
    spec_d = None
    if body.spec:
        try:
            spec_d = spec.parse({k: v for k, v in body.spec.items()
                                 if k != "as_of"}).to_dict()
        except spec.SpecError as exc:
            raise HTTPException(422, detail=exc.messages) from None
    as_of = body.as_of or "latest"
    i = evaluator._row_at(panel, as_of)
    if i is None:
        raise HTTPException(422, detail=[f"no data for {sym} on or before {as_of}"])
    if any(e["symbol"] == sym and e.get("spec_hash") == (
            dsl.spec_hash(spec_d) if spec_d else None) for e in _wl_read()):
        raise HTTPException(409, detail=[f"{sym} is already on the watchlist"
                                         + (" for this screen" if spec_d else "")])
    entry = {"id": _uuid.uuid4().hex[:12],
             "ts": _dt.datetime.now().isoformat(timespec="seconds"),
             "symbol": sym, "tagged_date": str(panel.index[i].date()),
             "spec": ({**spec_d, "as_of": "latest"} if spec_d else None),
             "spec_hash": dsl.spec_hash(spec_d) if spec_d else None,
             "close_at_tag": round(float(panel["close"].iloc[i]), 2),
             "stop": body.stop, "note": body.note, "universe_id": _universe_id()}
    _wl_write(_wl_read() + [entry])
    return _enrich(entry, st)


@router.patch("/watchlist/{item_id}", response_model=WatchItem)
def watchlist_patch(item_id: str, body: WatchPatchIn) -> WatchItem:
    entries = _wl_read()
    for e in entries:
        if e.get("id") == item_id:
            if body.stop is not None:
                e["stop"] = body.stop or None
            if body.note is not None:
                e["note"] = body.note.strip() or None
            _wl_write(entries)
            return _enrich(e, _state())
    raise HTTPException(404, detail=[f"no watchlist entry {item_id!r}"])


@router.delete("/watchlist/{item_id}")
def watchlist_delete(item_id: str) -> dict:
    entries = _wl_read()
    kept = [e for e in entries if e.get("id") != item_id]
    if len(kept) == len(entries):
        raise HTTPException(404, detail=[f"no watchlist entry {item_id!r}"])
    _wl_write(kept)
    return {"removed": True}


# ------------------------------------------------------------------ sizing
class SizingIn(BaseModel):
    symbols: list[str] | None = Field(None, description="ranked; or give spec")
    spec: dict[str, Any] | None = Field(None, description="size this screen's matches")
    as_of: str | None = None
    capital: float = Field(gt=0)
    method: Literal["risk", "inverse_vol", "equal"] = "risk"
    risk_pct: float = Field(1.0, gt=0, le=10)
    max_positions: int = Field(10, ge=1, le=50)
    max_position_pct: float = Field(15.0, gt=0, le=100)
    sector_cap_pct: float = Field(30.0, gt=0, le=100)
    min_ticket: float = Field(5000.0, ge=0)
    heat_cap_pct: float | None = Field(6.0, gt=0, le=100,
                                       description="total risk to stops; null = off")
    realistic: bool = Field(True, description="Zerodha costs + gap risk")


class PositionCosts(BaseModel):
    buy: float
    sell: float
    entry: float
    charges: float
    slippage: float
    total: float
    pct: float


class Position(BaseModel):
    symbol: str
    name: str | None = None
    sector: str
    entry: float
    shares: int
    value: float
    pct_of_capital: float
    stop_level: float
    risk: float
    rationale: str
    gap_pct: float | None = None
    turnover_cr: float | None = None
    costs: PositionCosts | None = None


class Excluded(BaseModel):
    symbol: str
    reason: str


class SizingSummary(BaseModel):
    deployed: float
    cash: float
    portfolio_risk: float
    largest_sector: str | None = None
    n_positions: int
    round_trip_costs: float | None = None
    entry_costs: float | None = None
    heat_pct: float | None = None


class SectorExposure(BaseModel):
    sector: str
    value: float
    pct: float


class SizingOut(BaseModel):
    as_of: str
    capital: float
    method: str
    positions: list[Position]
    excluded: list[Excluded]
    summary: SizingSummary
    sectors: list[SectorExposure]
    baseline: SizingSummary | None = Field(None, description="equal weight, same caps")
    baseline_positions: int | None = None
    costs_source: str
    assumptions: list[str]
    data_version: str


@router.post("/sizing", response_model=SizingOut)
def sizing(body: SizingIn) -> SizingOut:
    from . import allocate, costs
    st = _state()
    uid = _universe_id()
    as_of = body.as_of or "latest"
    if body.symbols:
        symbols = [s.strip().upper() for s in body.symbols if s.strip()]
    elif body.spec:
        ran = run(RunIn(spec=body.spec, as_of=as_of))
        symbols = [m.symbol for m in ran.matches]
    else:
        raise HTTPException(422, detail=["give symbols or a spec"])
    if not symbols:
        raise HTTPException(422, detail=["nothing to size: the screen has no matches"])
    panels = st.get("panels_all", st["panels"])
    try:
        res = allocate.allocate(
            symbols, panels, st["universe"], body.capital, method=body.method,
            risk_pct=body.risk_pct, max_positions=body.max_positions,
            max_position_pct=body.max_position_pct,
            sector_cap_pct=body.sector_cap_pct, min_ticket=body.min_ticket,
            as_of=as_of, realistic=body.realistic,
            heat_cap_pct=body.heat_cap_pct)
    except ValueError as exc:
        raise HTTPException(422, detail=[str(exc)]) from None
    uni = st["universe"]
    names = (dict(zip(uni["symbol"], uni["name"])) if uni is not None
             and "name" in uni.columns else {})
    positions = [Position(**{**p, "name": names.get(p["symbol"])})
                 for p in res["positions"]]
    by_sector: dict[str, float] = {}
    for p in positions:
        by_sector[p.sector] = by_sector.get(p.sector, 0.0) + p.value
    sectors = sorted((SectorExposure(sector=k, value=round(v, 2),
                                     pct=round(100 * v / body.capital, 2))
                      for k, v in by_sector.items()), key=lambda x: -x.value)
    base = res.get("baseline")
    day = next((evaluator._row_at(panels[s], as_of) for s in symbols
                if s in panels), None)
    as_of_day = (str(panels[symbols[0]].index[day].date())
                 if day is not None and symbols[0] in panels else str(as_of))
    assumptions = [
        "Stop = entry - 2 x ATR(14).",
        ("Risk per share adds the stock's 95th-percentile overnight gap-down "
         "(last 250 days) and round-trip costs: a stop can't fill above the "
         "next open." if body.realistic else
         "Risk per share = the stop distance only (no gaps, no costs)."),
        (f"Total risk to stops is capped at {body.heat_cap_pct:g}% of capital."
         if body.heat_cap_pct else "No portfolio heat cap."),
        "Slippage is an estimate (half-spread by 20-day median turnover).",
        "Equal weight under the same caps is shown for comparison.",
    ]
    return SizingOut(
        as_of=as_of_day, capital=body.capital, method=body.method,
        positions=positions,
        excluded=[Excluded(**e) for e in res["excluded"]],
        summary=SizingSummary(**res["summary"]), sectors=sectors,
        baseline=SizingSummary(**base["summary"]) if base else None,
        baseline_positions=len(base["positions"]) if base else None,
        costs_source=costs.RATES_SOURCE, assumptions=assumptions,
        data_version=data_version.current_id(uid))


# ------------------------------------------------------------------ pairs
# Discovery and monitoring only: formation stats, live z against frozen
# formation stats, the out-of-sample record, and the hand-off CSV.
# Execution, stops and P&L stay in the pairstrader repo.
class PairRow(BaseModel):
    pair: str
    sector: str
    short_leg: str
    long_leg: str
    hedge_ratio: float = Field(description="elasticity: log(short) on log(long)")
    hedge_units: float | None = Field(
        None, description="long shares per short share at the last close")
    coint_p: float | None = Field(None, description="Engle-Granger p-value")
    coint_q: float | None = Field(
        None, description="Benjamini-Hochberg q-value across this formation run")
    ssd: float
    half_life: float | None
    half_life_tradable: bool
    convergence_rate: float | None = Field(
        None, description="in-sample: share of |z|>=2 excursions back to |z|<=0.5 in 20 bars")
    n_excursions: int
    stab_windows: int | None = None
    stab_coint: float | None = None
    stab_hedge: float | None = None
    stab_half_life: float | None = None
    oos_convergence: float | None = None
    oos_excursions: int | None = None
    oos_std_ratio: float | None = None
    z_now: float | None = None
    signal: bool = False
    tradeable: bool | None = None
    direction: str | None = None
    days_in_signal: int | None = None
    z_trail: list[float] = Field(default_factory=list, description="last 60 z values")
    short_lot: int | None = None
    lot_notional: float | None = Field(
        None, description="short-leg value of one lot at the last close, rupees")
    formation_end: str


class PairsFormation(BaseModel):
    n_formed: int
    n_p05: int = Field(description="pairs with Engle-Granger p < 0.05")
    expected_by_chance: float = Field(description="5% of n_formed")
    n_q05: int = Field(description="pairs passing BH false-discovery control (q < 0.05)")
    formation_window: int
    formation_end: str | None
    formed_at: str | None
    stability_step: int
    stability_shortlist: int
    fno_file_date: str | None
    n_fno: int


class PairsOut(BaseModel):
    method: Literal["distance", "cointegration"]
    entry_z: float
    formation: PairsFormation
    n_signals: int
    pairs: list[PairRow]
    notes: list[str]
    data_version: str


class PairPoint(BaseModel):
    time: str
    z: float
    short: float = Field(description="short leg, rebased to 100 at the first date")
    long: float = Field(description="long leg, rebased to 100")


class PairDetailOut(BaseModel):
    row: PairRow
    points: list[PairPoint]
    formation_start: str
    formation_end: str
    entry_z: float
    exit_z: float
    short_close: float
    long_close: float
    long_lot: int | None
    long_shares_per_lot: float | None = Field(
        None, description="long shares to hedge one short lot")
    long_notional_per_lot: float | None
    data_version: str


def _pairs_inputs():
    from . import pairs as pairs_mod, universe as universe_mod
    uid = _universe_id()
    if uid not in pairs_mod.SUPPORTED_UNIVERSES:
        raise HTTPException(422, f"pairs need sector data; only "
                                 f"{list(pairs_mod.SUPPORTED_UNIVERSES)} have it")
    st = _state()
    if st.get("mode") == "demo":
        raise HTTPException(409, "pairs need real prices: run "
                                 "`python -m screener.cli backfill` first")
    uni = st["universe"]            # already loaded with the panels
    try:
        fno = universe_mod.fetch_fno_eligible()
    except Exception as exc:  # noqa: BLE001 — first run with NSE unreachable
        raise HTTPException(503, f"the NSE F&O list isn't available yet ({exc}); "
                                 "pairs need it to pick the short leg") from exc
    formed = pairs_mod.load_or_form(uid, st["panels"], uni,
                                    config.liquidity_gate_cr(uid), fno)
    return st, formed, fno, universe_mod.fno_lot_sizes()


def _pair_row(r: dict, lots: dict) -> PairRow:
    from . import pairs as pairs_mod
    ev = pairs_mod.pair_evidence(r)
    sc, lc = _num(r.get("short_close")), _num(r.get("long_close"))
    lot = lots.get(r["short_leg"])
    units = (pairs_mod.hedge_units(r["hedge_ratio"], sc, lc)
             if sc and lc else None)
    clean = {k: (None if isinstance(v, float) and math.isnan(v) else v)
             for k, v in ev.items()}
    for k in ("stab_windows", "oos_excursions", "n_excursions", "days_in_signal"):
        if clean.get(k) is not None:
            clean[k] = int(clean[k])
    clean["half_life_tradable"] = bool(clean.get("half_life_tradable"))
    if clean.get("tradeable") is not None:
        clean["tradeable"] = bool(clean["tradeable"])
    return PairRow(
        **{k: clean.get(k) for k in PairRow.model_fields
           if k in clean and k not in ("z_trail",)},
        hedge_units=round(units, 4) if units else None,
        signal=bool(r.get("signal", False)),
        z_trail=[float(v) for v in (r.get("z_trajectory") or [])],
        short_lot=lot, lot_notional=round(lot * sc, 0) if lot and sc else None)


@router.get("/pairs", response_model=PairsOut)
def pairs_list(method: Literal["distance", "cointegration"] = "distance",
               entry_z: float = 2.0, limit: int = 100,
               signals_only: bool = False) -> PairsOut:
    """The top `limit` pairs by the chosen ranking with their live z.
    Live z is computed for those rows only: a signal on a pair that
    ranks nowhere is not one worth showing."""
    from . import pairs as pairs_mod, universe as universe_mod
    st, formed, fno, lots = _pairs_inputs()
    ranked = pairs_mod.rank_pairs(formed, method=method).head(max(1, min(limit, 500)))
    live = pairs_mod.live_state(ranked, st["panels"], entry_z=entry_z)
    rows = live.to_dict("records") if not live.empty else []
    if signals_only:
        rows = [r for r in rows if r.get("signal")]
    n = len(formed)
    n_p = int((formed["coint_p"] < pairs_mod.ADF_P_GATE).sum()) if n else 0
    n_q = int((formed["coint_q"] < pairs_mod.FDR_Q_GATE).sum()) if n else 0
    store = config.pairs_store(_universe_id())
    import datetime as dt
    formation = PairsFormation(
        n_formed=n, n_p05=n_p, expected_by_chance=round(0.05 * n, 2), n_q05=n_q,
        formation_window=pairs_mod.FORMATION_WINDOW,
        formation_end=(str(formed["formation_end"].max()) if n else None),
        formed_at=(dt.datetime.fromtimestamp(store.stat().st_mtime)
                   .isoformat(timespec="minutes") if store.exists() else None),
        stability_step=pairs_mod.STABILITY_STEP,
        stability_shortlist=pairs_mod.STABILITY_SHORTLIST,
        fno_file_date=universe_mod.fno_file_date(), n_fno=len(fno))
    notes = [
        "Same-sector pairs, both legs liquid, short leg F&O-eligible. Spread = "
        "log(short) - (intercept + hedge ratio x log(long)), with mean, std and "
        "hedge ratio frozen at formation.",
        f"Out-of-sample record: the pair re-formed on up to "
        f"{pairs_mod.STABILITY_MAX_WINDOWS} earlier {pairs_mod.FORMATION_WINDOW}-bar "
        f"windows, each judged on the {pairs_mod.STABILITY_STEP} bars after it.",
        "Discovery and monitoring only: no fills, costs, stops or P&L "
        "(those belong to pairstrader).",
    ]
    made = pairs_mod.formed_at(_universe_id())
    if made and pairs_mod.REFORM == "weekly":
        when = pd.Timestamp(made, unit="s", tz="Asia/Kolkata").strftime("%a %d %b")
        notes.insert(0, f"Pairs chosen {when}; they are re-chosen every Saturday "
                        f"after the weekly review. Z-scores use today's prices.")
    if method == "cointegration" and n_q == 0:
        notes.insert(0, f"No pair passes false-discovery control: {n_p} of {n} "
                        f"pass p < 0.05, about the {0.05 * n:.0f} chance alone "
                        f"would give.")
    return PairsOut(method=method, entry_z=entry_z, formation=formation,
                    n_signals=sum(1 for r in rows if r.get("signal")),
                    pairs=[_pair_row(r, lots) for r in rows], notes=notes,
                    data_version=data_version.current_id())


@router.get("/pairs/detail", response_model=PairDetailOut)
def pair_detail(short: str, long: str, days: int = 500,
                entry_z: float = 2.0) -> PairDetailOut:
    import numpy as np
    from . import pairs as pairs_mod
    st, formed, fno, lots = _pairs_inputs()
    hit = formed[(formed["short_leg"] == short) & (formed["long_leg"] == long)]
    if hit.empty:
        raise HTTPException(404, f"{short} / {long} is not a formed pair")
    panels = st["panels"]
    live = pairs_mod.live_state(hit, panels, entry_z=entry_z)
    if live.empty:
        raise HTTPException(404, "no overlapping prices for this pair")
    r = live.iloc[0].to_dict()
    common = panels[short].index.intersection(panels[long].index)
    s, l = panels[short].loc[common, "close"], panels[long].loc[common, "close"]
    ok = s.notna() & l.notna() & (s > 0) & (l > 0)
    s, l = s[ok].tail(days), l[ok].tail(days)
    z = (pairs_mod.spread_series(r, s, l) - r["spread_mean"]) / r["spread_std"]
    f_end = pd.Timestamp(r["formation_end"])
    in_form = common[common <= f_end][-pairs_mod.FORMATION_WINDOW:]
    sc, lc = float(s.iloc[-1]), float(l.iloc[-1])
    lot, long_lot = lots.get(short), lots.get(long)
    per_lot = pairs_mod.hedge_units(r["hedge_ratio"], sc, lc) * lot if lot else None
    return PairDetailOut(
        row=_pair_row(r, lots),
        points=[PairPoint(time=str(d.date()), z=round(float(zv), 3),
                          short=round(float(100 * sv / s.iloc[0]), 2),
                          long=round(float(100 * lv / l.iloc[0]), 2))
                for d, zv, sv, lv in zip(s.index, z, s, l) if np.isfinite(zv)],
        formation_start=str(in_form[0].date()), formation_end=r["formation_end"],
        entry_z=entry_z, exit_z=pairs_mod.CONVERGENCE_EXIT_Z,
        short_close=sc, long_close=lc, long_lot=long_lot,
        long_shares_per_lot=round(per_lot, 1) if per_lot else None,
        long_notional_per_lot=round(per_lot * lc, 0) if per_lot else None,
        data_version=data_version.current_id())


@router.get("/pairs/export.csv")
def pairs_export(method: Literal["distance", "cointegration"] = "distance",
                 entry_z: float = 2.0, limit: int = 100,
                 signals_only: bool = True):
    """The pairstrader hand-off CSV (draft contract, see pairs.py)."""
    import io
    from fastapi.responses import Response
    from . import pairs as pairs_mod
    st, formed, fno, lots = _pairs_inputs()
    ranked = pairs_mod.rank_pairs(formed, method=method).head(max(1, min(limit, 500)))
    live = pairs_mod.live_state(ranked, st["panels"], entry_z=entry_z)
    if signals_only and not live.empty:
        live = live[live["signal"]]
    if not live.empty:
        live = live.assign(short_lot=[lots.get(x) for x in live["short_leg"]])
    buf = io.StringIO()
    if live.empty:
        buf.write(",".join(pairs_mod.PAIRSTRADER_CSV_COLUMNS) + "\n")
    else:
        pairs_mod.export_pairstrader_csv(live, buf)
    name = f"pairs_{method}_{st['as_of']}.csv"
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ------------------------------------------------------------------ events
# Stock-specific events: NSE filings, results dates, deals, insider
# trades, F&O bans (screener/events.py) and unusual moves computed from
# the panels. Filed events come from `update` / `events-refresh`.
class Event(BaseModel):
    uid: str
    symbol: str
    date: str
    time: str | None = None
    source: str
    category: str
    importance: Literal["high", "medium", "low"]
    title: str
    detail: str | None = None
    url: str | None = None
    value_cr: float | None = None


class UnusualMove(BaseModel):
    date: str
    ret: float
    expected: float | None = Field(None, description="sector median (or beta x market) that day")
    abnormal: float | None
    z: float | None = Field(None, description="abnormal return in its own trailing 60-day sds")
    vol_ratio: float | None = Field(None, description="volume / 50-day median")
    gap: float | None
    basis: Literal["sector", "market"]
    events: list[str] = Field(default_factory=list, description="uids of events filed that day or the day before")


class SourceStatus(BaseModel):
    name: str
    ok: bool | None
    at: str | None = None
    error: str | None = None


class SymbolEventsOut(BaseModel):
    symbol: str
    upcoming: list[Event]
    recent: list[Event]
    moves: list[UnusualMove]
    sources: list[SourceStatus]
    notes: list[str]


class MoverRow(UnusualMove):
    symbol: str
    name: str | None = None
    sector: str | None = None
    linked: list[Event] = Field(default_factory=list)


class MoversOut(BaseModel):
    date: str
    movers: list[MoverRow]
    notes: list[str]
    data_version: str


class WatchEventsOut(BaseModel):
    symbols: list[str]
    upcoming: list[Event]
    recent: list[Event]
    sources: list[SourceStatus]


_MOVES: dict = {}


def _move_frames(st: dict):
    from . import events as ev
    key = (id(st["panels"]), st.get("as_of"))
    if key not in _MOVES:
        _MOVES.clear()
        _MOVES[key] = ev.move_frames(st["panels"], st["universe"],
                                     st.get("benchmark"))
    return _MOVES[key]


def _event(r) -> Event:
    d = r._asdict() if hasattr(r, "_asdict") else dict(r)
    return Event(
        uid=d["uid"], symbol=d["symbol"], date=str(pd.Timestamp(d["date"]).date()),
        time=d.get("time") if isinstance(d.get("time"), str) else None,
        source=d["source"], category=d["category"],
        importance=d["importance"] if d["importance"] in ("high", "medium", "low") else "low",
        title=d["title"], detail=(d.get("detail") or None) if isinstance(d.get("detail"), str) else None,
        url=d.get("url") if isinstance(d.get("url"), str) else None,
        value_cr=_num(d.get("value_cr")))


def _sources() -> list[SourceStatus]:
    from . import events as ev
    st = ev.read_status()
    return [SourceStatus(name=s, ok=(st.get(s) or {}).get("ok"),
                         at=(st.get(s) or {}).get("at"),
                         error=(st.get(s) or {}).get("error"))
            for s in ev.SOURCES]


def _move(day, row, uids=()) -> dict:
    return dict(date=str(pd.Timestamp(day).date()), ret=float(row["ret"]),
                expected=_num(row["expected"]), abnormal=_num(row["abnormal"]),
                z=_num(row["z"]), vol_ratio=_num(row["vol_ratio"]),
                gap=_num(row["gap"]), basis=row["basis"], events=list(uids))


@router.get("/symbols/{symbol}/events", response_model=SymbolEventsOut)
def symbol_events(symbol: str, days: int = 180, ahead: int = 60) -> SymbolEventsOut:
    from . import events as ev
    symbol = symbol.upper()
    st = _state()
    as_of = pd.Timestamp(st["as_of"])
    start = as_of - pd.Timedelta(days=days)
    df = ev.for_symbol(symbol, start=start,
                       end=as_of + pd.Timedelta(days=ahead))
    upcoming = df[df["date"] > as_of].sort_values("date")
    recent = df[df["date"] <= as_of]
    moves_out = []
    if st.get("mode") != "demo" or symbol in st["panels"]:
        f = _move_frames(st)
        moves = ev.flag_moves(f, symbol, start=start)
        moves = moves[moves.index <= as_of]
        links = ev.link_events(moves, recent, f.ret.index)
        moves_out = [UnusualMove(**_move(d, r, links.get(d, [])))
                     for d, r in moves.sort_index(ascending=False).iterrows()]
    notes = []
    if not ev.store_path().exists():
        notes.append("No NSE events fetched yet: run `python -m screener.cli "
                     "events-refresh --days-back 365` once (update keeps the "
                     "last week current after that).")
    return SymbolEventsOut(
        symbol=symbol,
        upcoming=[_event(r) for r in upcoming.itertuples(index=False)],
        recent=[_event(r) for r in recent.itertuples(index=False)],
        moves=moves_out, sources=_sources(), notes=notes)


@router.get("/events/movers", response_model=MoversOut)
def movers(as_of: str | None = None, limit: int = 15,
           watchlist_only: bool = False) -> MoversOut:
    """The day's most stock-specific moves (abnormal vs sector/market,
    or a volume spike), each with any filing from that day or the day
    before."""
    from . import events as ev
    st = _state()
    f = _move_frames(st)
    syms = {e["symbol"] for e in _wl_read()} if watchlist_only else None
    top = ev.movers_on(f, as_of or st["as_of"], limit=max(1, min(limit, 100)),
                       symbols=syms)
    day = top["date"].iloc[0] if len(top) else pd.Timestamp(as_of or st["as_of"])
    evs = ev.load(list(top.index), start=day - pd.Timedelta(days=5), end=day) \
        if len(top) else ev.load([])
    uni = st["universe"].set_index("symbol") if "symbol" in st["universe"] else None
    rows = []
    for sym, r in top.iterrows():
        mine = evs[evs["symbol"] == sym]
        links = ev.link_events(pd.DataFrame(index=[day]), mine, f.ret.index)
        linked = mine[mine["uid"].isin(links.get(day, []))]
        rows.append(MoverRow(
            **_move(day, r, links.get(day, [])), symbol=sym,
            name=(_text(uni.at[sym, "name"]) if uni is not None and sym in uni.index
                  and "name" in uni.columns else None),
            sector=(_text(uni.at[sym, "industry"]) if uni is not None and sym in uni.index
                    and "industry" in uni.columns else None),
            linked=[_event(x) for x in linked.itertuples(index=False)][:3]))
    notes = [f"Flagged: abnormal return (vs the sector's median that day, or "
             f"beta x {st.get('benchmark_label') or 'the index'} for thin sectors) "
             f"of at least {ev.MOVE_MIN_ABS:.0%} and either {ev.MOVE_Z:g} of its own "
             f"60-day sds or on {ev.VOLUME_SPIKE:g}x its 50-day median volume.",
             "Linked filings are those dated that day or the trading day before; "
             "a missing link means none was filed, not that there was no cause."]
    return MoversOut(date=str(pd.Timestamp(day).date()), movers=rows, notes=notes,
                     data_version=data_version.current_id())


@router.get("/events/watchlist", response_model=WatchEventsOut)
def watchlist_events(ahead: int = 21, back: int = 7) -> WatchEventsOut:
    from . import events as ev
    st = _state()
    syms = sorted({e["symbol"] for e in _wl_read()})
    as_of = pd.Timestamp(st["as_of"])
    if not syms:
        return WatchEventsOut(symbols=[], upcoming=[], recent=[], sources=_sources())
    df = pd.concat([f for f in (ev.load(syms, as_of - pd.Timedelta(days=back),
                                        as_of + pd.Timedelta(days=ahead)),
                                ev.corporate_action_events(syms)) if not f.empty]
                   or [ev.load([])], ignore_index=True)
    df = df[(df["date"] >= as_of - pd.Timedelta(days=back))
            & (df["date"] <= as_of + pd.Timedelta(days=ahead))]
    up = df[df["date"] > as_of].sort_values("date")
    rec = df[(df["date"] <= as_of) & (df["importance"] != "low")].sort_values(
        "date", ascending=False)
    return WatchEventsOut(symbols=syms,
                          upcoming=[_event(r) for r in up.itertuples(index=False)],
                          recent=[_event(r) for r in rec.itertuples(index=False)],
                          sources=_sources())


# ------------------------------------------------------------------ intraday
class IntradayBar(BaseModel):
    t: int = Field(description="bar start, seconds since epoch on IST wall time (chart-ready)")
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    v: int
    vwap: float


class IntradaySession(BaseModel):
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    or_high: float | None = Field(None, description="first-30-minute high")
    or_low: float | None
    close_30m_volume_share: float | None = Field(None, description="share of volume in the last 30 minutes")


class IntradayOut(BaseModel):
    symbol: str
    interval: str
    bars: list[IntradayBar]
    sessions: list[IntradaySession]
    source: str
    fetched_at: str | None
    stale: bool
    error: str | None
    max_days: int
    notes: list[str]


@router.get("/symbols/{symbol}/intraday", response_model=IntradayOut)
def symbol_intraday(symbol: str, interval: str = "5m",
                    days: int | None = None) -> IntradayOut:
    from . import intraday
    symbol = symbol.upper()
    if _state().get("mode") == "demo":
        raise HTTPException(409, "intraday bars need the live data mode "
                                 "(demo data is daily only)")
    try:
        bars, meta = intraday.get_bars(symbol, interval, days)
    except intraday.IntradayError as exc:
        raise HTTPException(503, str(exc)) from exc
    bars = intraday.with_vwap(bars)
    epoch = pd.Timestamp("1970-01-01")
    out_bars = [IntradayBar(t=int((ts - epoch).total_seconds()), o=r.open,
                            h=r.high, l=r.low, c=r.close, v=int(r.volume),
                            vwap=round(float(r.vwap), 2))
                for ts, r in zip(bars.index, bars.itertuples(index=False))]
    sess = intraday.sessions(bars)
    return IntradayOut(
        symbol=symbol, interval=interval, bars=out_bars,
        sessions=[IntradaySession(date=str(d.date()), open=r.open, high=r.high,
                                  low=r.low, close=r.close, volume=int(r.volume),
                                  or_high=_num(r.or_high), or_low=_num(r.or_low),
                                  close_30m_volume_share=_num(r.close_30m_volume_share))
                  for d, r in sess.iterrows()],
        source=meta["source"], fetched_at=meta["fetched_at"], stale=meta["stale"],
        error=meta["error"], max_days=meta["max_days"],
        notes=["Yahoo intraday data is delayed and can miss bars; volume is "
               "NSE-only. History beyond Yahoo's window builds up in the "
               "local cache as you use it."])


# ------------------------------------------------------------------ cohorts: trade management
# Cohorts frozen by the cohort tracker, replayed under ATR stops and
# pyramiding (screener/trade_mgmt.py) next to plain holding.
class CohortItem(BaseModel):
    cohort_id: str
    label: str
    english: str
    spec_hash: str
    mode: Literal["forward", "replay"]
    status: str
    created: str
    entry_date: str | None
    n_symbols: int
    current_net: float | None = Field(None, description="hold, entry to latest close, net of the tracker's cost")
    milestones: dict[str, float | None] = Field(default_factory=dict, description="frozen net return at 5/20/60 bars")


class CohortsOut(BaseModel):
    cohorts: list[CohortItem]
    screens: dict[str, int] = Field(description="spec_hash -> number of cohorts")


class RulesOut(BaseModel):
    key: str
    label: str
    description: str
    stop_mult: float | None
    trail: str | None
    trail_mult: float
    channel_exit: int | None
    add_step: float | None
    max_units: int
    add_size: str
    trigger: str
    atr_period: int


class StrategySummary(BaseModel):
    n: int
    ret: float | None = Field(None, description="weighted return per rupee of first units, net of costs")
    vs_hold: float | None = None
    mean_r: float | None = Field(None, description="mean P&L in R (1R = 2 x 20-day ATR at entry)")
    median_r: float | None = None
    win_rate: float | None = None
    worst: float | None = None
    best: float | None = None
    stopped: float | None = Field(None, description="share of names exited by a stop or channel")
    days_held: float | None = None
    peak_capital: float | None = Field(None, description="peak money deployed per rupee of first units")
    ret_on_peak: float | None = None
    costs: float | None = None
    thin: bool


class TradeRow(BaseModel):
    symbol: str
    entry_px: float
    atr: float
    initial_stop: float | None
    exit_date: str
    exit_px: float
    exit_reason: str
    days_held: int
    units: int
    avg_cost: float
    ret: float
    r: float
    mfe: float
    mae: float
    peak_capital: float
    adds: list[dict]


class StrategyOut(BaseModel):
    rules: RulesOut
    summary: StrategySummary
    curve: list[LinePoint]
    trades: list[TradeRow]


class TradeMgmtOut(BaseModel):
    cohort: CohortItem
    entry_date: str
    end_date: str
    horizon: int | None
    horizon_not_reached: bool
    strategies: list[StrategyOut]
    notes: list[str]
    costs_source: str


class PooledStrategy(BaseModel):
    rules: RulesOut
    summary: StrategySummary


class ScreenTradeMgmtOut(BaseModel):
    spec_hash: str
    label: str
    horizon: int | None
    n_cohorts: int
    n_forward: int
    n_replay: int
    strategies: list[PooledStrategy]
    notes: list[str]


_TM_NOTES = [
    "Same names, same entry (next open after the cohort was made), same window as the cohort; "
    "only the exits and add-ons differ. Hold is the cohort's own return, net of the same costs.",
    "Research: stops add value only when returns persist; under a random walk they can't "
    "(Kaminski & Lo 2014). On individual stocks, tight stops lost to buy-and-hold mostly "
    "through costs (Lo & Remorov 2017), so only wide, ATR-scaled stops are tested here.",
    "Conservative fills: a gap through a stop fills at the open; if one bar hits both an add "
    "and the stop, the add is assumed to fill first. Trailing levels use data up to the "
    "previous close only.",
    "These rule sets are fixed in advance, not tuned to your data. A rule that beats Hold "
    "on one cohort is noise until it does so across many (see the screen-level table).",
]


def _cohort_label(c: dict) -> tuple[str, str]:
    english = dsl.describe(c["spec"]) if c.get("spec") else ""
    name = (c.get("name") or c.get("notes") or "").strip()
    if not name:
        for p in presets.PRESETS if isinstance(presets.PRESETS, list) else presets.PRESETS.values():
            if dsl.spec_hash(p["spec"]) == c["spec_hash"]:
                name = p["name"]
                break
    return (name or english[:80] or c["cohort_id"]), english


def _cohort_item(c: dict, panels: dict) -> CohortItem:
    from . import cohorts as cohorts_mod
    label, english = _cohort_label(c)
    cur = cohorts_mod.current_snapshot(c, panels) if c.get("entry_date") else None
    return CohortItem(
        cohort_id=c["cohort_id"], label=label, english=english, spec_hash=c["spec_hash"],
        mode=c.get("mode", "forward"), status=c.get("status", ""),
        created=str(c.get("created_ts", ""))[:16], entry_date=c.get("entry_date"),
        n_symbols=len(c.get("symbols", [])),
        current_net=(cur or {}).get("net"),
        milestones={k: (v or {}).get("net") if isinstance(v, dict) else None
                    for k, v in (c.get("milestones") or {}).items()})


def _cohorts_list(st: dict) -> list[dict]:
    from . import cohorts as cohorts_mod
    return cohorts_mod.list_cohorts(_universe_id(), st.get("panels_all", st["panels"]),
                                    config.liquidity_gate_cr(_universe_id()))


def _rule_sets(custom: dict) -> list:
    from . import trade_mgmt as tm
    sets = list(tm.PRESETS.values())
    if any(v is not None for v in custom.values()):
        sets.append(tm.custom_rules(**custom))
    return sets


def _rules_out(r) -> RulesOut:
    from . import trade_mgmt as tm
    return RulesOut(**tm.rules_dict(r))


@router.get("/cohorts", response_model=CohortsOut)
def cohorts_list() -> CohortsOut:
    st = _state()
    items = [_cohort_item(c, st.get("panels_all", st["panels"])) for c in _cohorts_list(st)]
    items.sort(key=lambda x: x.created, reverse=True)
    counts: dict[str, int] = {}
    for i in items:
        counts[i.spec_hash] = counts.get(i.spec_hash, 0) + 1
    return CohortsOut(cohorts=items, screens=counts)


class CohortCreateIn(BaseModel):
    spec: dict[str, Any]
    symbols: list[str] = Field(min_length=1, max_length=200)
    name: str = Field("", max_length=120)
    as_of: str | None = Field(None, description="a past date makes a replay cohort")


class Scorecard(BaseModel):
    """The evidence protocol's verdict for one screen (EVIDENCE_PROTOCOL.md,
    signed 2026-07-25): retirement per §2, promotion per §3, at 20 bars."""
    spec_hash: str
    name: str
    n_forward: int = Field(description="forward (out-of-sample) cohorts")
    n_replay: int
    days_elapsed: int | None = Field(None, description="days since the first forward cohort's entry")
    verdict: str = Field(description="retain | watch | retire | insufficient_evidence")
    eligible: bool = Field(description=">= 6 forward cohorts and >= 90 days")
    oos_mean_excess: float | None = Field(None, description="20-bar out-of-sample mean excess, net")
    oos_hit_rate: float | None = None
    oos_n_cohorts: int = Field(0, description="cohorts that have reached 20 bars")
    is_mean_excess: float | None = Field(None, description="20-bar backtest mean excess, net")
    promotion: bool = Field(description="§3: eligible, OOS mean > 0, hit rate >= 55%, backtest agrees in sign")
    needs: str = Field(description="what's missing before a verdict, in words")


def _scorecard(st: dict, spec_hash: str, name: str, cohorts: list[dict]) -> Scorecard:
    import json as _json

    from . import cohorts as cohorts_mod, webapp
    uid = _universe_id()
    log = []
    if webapp.BACKTEST_LOG_FILE.exists():
        log = [webapp.migrate_backtest_log_entry(_json.loads(x))
               for x in webapp.BACKTEST_LOG_FILE.read_text().strip().splitlines() if x]
    sc = cohorts_mod.scorecard(uid, spec_hash, st.get("panels_all", st["panels"]),
                               config.liquidity_gate_cr(uid), backtest_log_entries=log)
    ret = sc.get("retirement") or {}
    h20 = (sc.get("horizons") or {}).get(20) or (sc.get("horizons") or {}).get("20") or {}
    is20 = (sc.get("in_sample") or {}).get(20) or (sc.get("in_sample") or {}).get("20") or {}
    is_mean = _num(((is20.get("excess_net") or {}).get("mean")) if is20 else None)
    oos_mean, hit = _num(h20.get("mean_excess_net")), _num(h20.get("hit_rate"))
    eligible = bool(ret.get("eligible"))
    promotion = bool(eligible and oos_mean is not None and oos_mean > 0 and hit is not None
                     and hit >= 0.55 and is_mean is not None and is_mean > 0)
    n_fwd = sum(1 for c in cohorts if c.get("mode", "forward") == "forward")
    days = ret.get("days_elapsed")
    short = []
    if n_fwd < ret.get("min_cohorts", 6):
        short.append(f"{ret.get('min_cohorts', 6) - n_fwd} more forward cohort(s)")
    if days is None or days < ret.get("min_days", 90):
        short.append(f"{ret.get('min_days', 90) - (days or 0)} more day(s)")
    return Scorecard(
        spec_hash=spec_hash, name=name, n_forward=n_fwd, n_replay=len(cohorts) - n_fwd,
        days_elapsed=days, verdict=str(ret.get("verdict", "insufficient_evidence")),
        eligible=eligible, oos_mean_excess=oos_mean, oos_hit_rate=hit,
        oos_n_cohorts=int(h20.get("n_cohorts") or 0), is_mean_excess=is_mean,
        promotion=promotion, needs=" and ".join(short) if short else "nothing: verdict is live")


def _screen_names() -> dict[str, str]:
    names = {dsl.spec_hash(p["spec"]): p["name"] for p in presets.active_presets()}
    return names


@router.get("/scorecards", response_model=list[Scorecard])
def scorecards() -> list[Scorecard]:
    """Every screen with at least one cohort: the weekly review table
    (EVIDENCE_PROTOCOL.md §4)."""
    st = _state()
    by_hash: dict[str, list[dict]] = {}
    for c in _cohorts_list(st):
        by_hash.setdefault(c["spec_hash"], []).append(c)
    names = _screen_names()
    out = []
    for h, cs in by_hash.items():
        name = names.get(h) or _cohort_label(cs[0])[0]
        out.append(_scorecard(st, h, name, cs))
    order = {"retire": 0, "watch": 1, "retain": 2, "insufficient_evidence": 3}
    out.sort(key=lambda x: (not x.promotion, order.get(x.verdict, 9), -x.n_forward))
    return out


@router.get("/scorecards/{spec_hash}", response_model=Scorecard)
def scorecard_one(spec_hash: str) -> Scorecard:
    st = _state()
    cs = [c for c in _cohorts_list(st) if c["spec_hash"] == spec_hash]
    name = _screen_names().get(spec_hash) or (_cohort_label(cs[0])[0] if cs else spec_hash)
    return _scorecard(st, spec_hash, name, cs)


@router.post("/cohorts", response_model=CohortItem)
def cohort_create(body: CohortCreateIn) -> CohortItem:
    """Track a screen's matches forward, equal weight (out-of-sample
    evidence; a past `as_of` makes a replay cohort instead)."""
    from fastapi.responses import JSONResponse

    from . import webapp
    out = webapp.create_cohort_endpoint(webapp.CohortCreateIn(
        spec=body.spec, symbols=[x.upper() for x in body.symbols], name=body.name,
        as_of=body.as_of if body.as_of not in (None, "latest") else None))
    if isinstance(out, JSONResponse):
        import json as _json
        raise HTTPException(out.status_code, detail=[_json.loads(out.body).get("error", "failed")])
    st = _state()
    return _cohort_item(out, st.get("panels_all", st["panels"]))


@router.get("/cohorts/{cohort_id}/trade-management", response_model=TradeMgmtOut)
def cohort_trade_management(
        cohort_id: str, horizon: int | None = None,
        stop_mult: float | None = None, trail: str | None = None,
        trail_mult: float | None = None, channel_exit: int | None = None,
        add_step: float | None = None, max_units: int | None = None,
        add_size: str | None = None, trigger: str | None = None) -> TradeMgmtOut:
    """Hold vs a fixed ATR stop vs a chandelier trail vs Turtle pyramiding
    vs chandelier + a lighter pyramid (+ your own rules, if any of the
    rule parameters are given), on one cohort's names and window."""
    from . import costs as costs_mod
    from . import trade_mgmt as tm
    st = _state()
    panels = st.get("panels_all", st["panels"])
    c = next((x for x in _cohorts_list(st) if x["cohort_id"] == cohort_id), None)
    if c is None:
        raise HTTPException(404, f"no cohort {cohort_id}")
    if not c.get("entry_date"):
        raise HTTPException(409, "cohort is still pending: no entry bar yet")
    custom = dict(stop_mult=stop_mult, trail=trail, trail_mult=trail_mult,
                  channel_exit=channel_exit, add_step=add_step, max_units=max_units,
                  add_size=add_size, trigger=trigger)
    res = tm.run_cohort(c, panels, _rule_sets(custom), horizon=horizon)
    weights = (c.get("weights") or {}).get("by_symbol") or {}
    strategies = []
    for s in res["strategies"]:
        strategies.append(StrategyOut(
            rules=_rules_out(s["rules"]), summary=StrategySummary(**s["summary"]),
            curve=[LinePoint(t=d, v=round(v, 5)) for d, v in tm.equity_curve(s["trades"], weights)],
            trades=[TradeRow(symbol=sym, **{k: v for k, v in t.items()
                                            if k in TradeRow.model_fields})
                    for sym, t in sorted(s["trades"].items(), key=lambda kv: kv[1]["ret"])]))
    notes = list(_TM_NOTES)
    if res["horizon_not_reached"]:
        notes.insert(0, f"This cohort hasn't reached {horizon} bars yet: results run to the latest bar.")
    if c.get("mode") == "replay":
        notes.insert(0, "Replay cohort: in-sample, like a backtest.")
    return TradeMgmtOut(cohort=_cohort_item(c, panels), entry_date=res["entry_date"],
                        end_date=res["end_date"], horizon=horizon,
                        horizon_not_reached=res["horizon_not_reached"],
                        strategies=strategies, notes=notes,
                        costs_source=costs_mod.RATES_SOURCE)


@router.get("/cohorts/screen/{spec_hash}/trade-management", response_model=ScreenTradeMgmtOut)
def screen_trade_management(spec_hash: str, horizon: int | None = 20,
                            include_replay: bool = False) -> ScreenTradeMgmtOut:
    """Every name from every cohort of one screen, pooled: does managing
    the trades beat holding them, across cohorts rather than on one?"""
    from . import trade_mgmt as tm
    st = _state()
    panels = st.get("panels_all", st["panels"])
    cs = [c for c in _cohorts_list(st) if c["spec_hash"] == spec_hash and c.get("entry_date")]
    if not cs:
        raise HTTPException(404, "no cohorts with an entry yet for this screen")
    fwd = [c for c in cs if c.get("mode", "forward") == "forward"]
    used = cs if include_replay else fwd
    cache: dict = {}
    results = [tm.run_cohort(c, panels, list(tm.PRESETS.values()), horizon, cache)
               for c in used]
    pooled = tm.aggregate(results)
    order = list(tm.PRESETS)
    notes = [f"{sum(1 for _ in used)} cohort(s), each name equally weighted, "
             f"{'to ' + str(horizon) + ' bars' if horizon else 'to the latest bar'}."]
    if not include_replay:
        notes.append("Forward cohorts only (out of sample). Replay cohorts are excluded "
                     "because they were made with the outcome already in the data.")
    if any(p["summary"]["thin"] for p in pooled.values()):
        notes.append(f"Fewer than {tm.MIN_NAMES} names: treat differences as noise.")
    return ScreenTradeMgmtOut(
        spec_hash=spec_hash, label=_cohort_label(cs[0])[0], horizon=horizon,
        n_cohorts=len(used), n_forward=len(fwd), n_replay=len(cs) - len(fwd),
        strategies=[PooledStrategy(rules=_rules_out(pooled[k]["rules"]),
                                   summary=StrategySummary(**pooled[k]["summary"]))
                    for k in order if k in pooled],
        notes=notes)
