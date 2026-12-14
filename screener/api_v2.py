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
