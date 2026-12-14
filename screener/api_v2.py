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
from typing import Any, Literal

import pandas as pd
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import config, data_version, dsl, evaluator, panel_store, presets, spec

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


class StatusOut(BaseModel):
    mode: Literal["live", "demo"]
    universe_id: str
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
    return StatusOut(
        mode=st["mode"], universe_id=uid, as_of=st["as_of"],
        stale=bool(st.get("stale", False)), age_days=st.get("age_days"),
        max_staleness_days=config.MAX_STALENESS_DAYS,
        data_version=DataVersion(**data_version.current(uid)),
        benchmark_label=data_ingest.benchmark_label(),
        membership=Membership(
            mode="point_in_time" if point_in_time else "current_list",
            members_today=len(panel_store.members_at(pit, "latest")),
            ever_members=len(pit)),
        config_hash=config.config_hash())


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
            for p in presets.active_presets()]


# ------------------------------------------------------------------ run
class RunIn(BaseModel):
    spec: dict[str, Any]
    as_of: str | None = Field(None, description="YYYY-MM-DD or latest")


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
    return RunOut(as_of=str(pd.Timestamp(day).date()),
                  english=dsl.describe(s), spec_hash=dsl.spec_hash(s),
                  universe_size=len(panels), n_matches=len(rows),
                  matches=rows, data_version=data_version.current_id(uid),
                  config_hash=config.config_hash())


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
        symbol=symbol.upper(), name=meta.get("name"),
        industry=meta.get("industry"),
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
    import json as _json
    p = _wl_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text("".join(_json.dumps(e) + "\n" for e in entries))
    tmp.replace(p)


def _bench_move(bench, start, end) -> float | None:
    if bench is None or len(bench) == 0:
        return None
    b = bench.sort_index()
    a = b.loc[:start]
    z = b.loc[:end]
    if not len(a) or not len(z) or not a.iloc[-1]:
        return None
    return round(100 * (float(z.iloc[-1]) / float(a.iloc[-1]) - 1), 2)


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
    item = dict(id=entry["id"], symbol=sym, name=meta.get("name"),
                industry=meta.get("industry"),
                tagged_date=entry["tagged_date"], days_held=0,
                close_at_tag=entry["close_at_tag"],
                stop=entry.get("stop"), note=entry.get("note"),
                spec_hash=entry.get("spec_hash"),
                screen=dsl.describe(spec_d) if spec_d else None)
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
             "stop": body.stop, "note": body.note}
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
