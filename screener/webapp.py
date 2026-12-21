"""Web backend.

    python -m screener.webapp          # http://127.0.0.1:8601

Endpoints
---------
GET  /             the single-page UI
GET  /api/status   data mode (live/demo), as-of date, universe size
GET  /api/health   cheap cron/uptime probe: store mtime + as-of, panel
                   count, benchmark presence, log writability, git version
POST /api/parse    {"query": str} -> {"spec", "english"} | 422 {"error"}
POST /api/screen   {"spec": dict} -> stats + matches with per-condition
                   evidence (and near-misses: stocks failing exactly one
                   condition, so the user sees the boundary of the filter)

Falls back to a synthetic 11-stock demo universe when no price store exists,
so the UI is explorable immediately after clone.
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):  # must run before any third-party import
    sys.exit(
        f"This project needs Python 3.11+ (you are on "
        f"{sys.version_info.major}.{sys.version_info.minor} at "
        f"{sys.executable}).\n"
        "On macOS this usually means the Command Line Tools Python was "
        "picked up.\nFix:\n"
        "    brew install python@3.12\n"
        "    python3.12 -m venv .venv && source .venv/bin/activate\n"
        "    pip install -r requirements.txt"
    )

import os as _os
import threading

import pandas as pd
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import (allocate, backtest, cohort_perf, cohorts as cohorts_mod, data_ingest,
              config, dsl, evaluator, explain, panel_store, universes)
from . import memo, storage

WARM_EVERY_SECONDS = 60


def _warm_up() -> dict[str, float]:
    """Get the expensive first-use work done in the background, so pages
    don't wait for it: load the panels, form pairs (~45 s after new
    data, measured 21 Dec), compute the day's stock-specific moves, run
    the followed and most-run screens (fills the weekly-bar and
    support/resistance memo: a weekly screen's first run was ~8 s), and
    refresh the cohorts. Each step is best-effort: a failure here is
    logged and the page that needs it will report it."""
    import sys as _sys
    uid = _ACTIVE_UNIVERSE
    import time as _time
    took: dict[str, float] = {}
    if not config.price_store(uid).exists() or _demo_forced():
        return took
    t = _time.perf_counter()
    try:
        st = _load_state(uid)
    except Exception as exc:  # noqa: BLE001 — the first request will report it
        print(f"[startup] warm-up failed: {exc}", file=_sys.stderr)
        return took
    took["load"] = _time.perf_counter() - t
    steps = []
    from . import pairs as pairs_mod, universe as uni_mod
    if uid in pairs_mod.SUPPORTED_UNIVERSES and config.fno_list_file().exists():
        steps.append(("pairs", lambda: pairs_mod.load_or_form(
            uid, st["panels"], st["universe"], config.liquidity_gate_cr(uid),
            uni_mod.fetch_fno_eligible())))
    from . import api_v2
    steps.append(("moves", lambda: api_v2._move_frames(st)))

    def weekly():
        from . import indicators
        for p in panel_store.members_at(st.get("panels_pit", st["panels"]), "latest").values():
            memo.get(p, "weekly", lambda p=p: indicators.compute_weekly_panel(p))
    steps.append(("weekly bars", weekly))
    steps.append(("screens", lambda: api_v2.picks(n=5)))
    steps.append(("cohorts", lambda: api_v2._cohorts_list(st)))
    for name, fn in steps:
        t = _time.perf_counter()
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            print(f"[warm-up] {name} failed: {exc}", file=_sys.stderr)
        took[name] = _time.perf_counter() - t
    return took


def _warm_loop() -> None:
    """Warm up at start, then again whenever the data changes (the 19:40
    update, a manual update, a universe switch), so the first page after
    an update is as quick as any other."""
    import sys as _sys
    import time as _time
    last = None
    while True:
        try:
            from . import pairs as _pairs
            # the Saturday re-forming time is part of the key, so the
            # weekly re-choice of pairs happens here, not on a page load
            key = (_ACTIVE_UNIVERSE, _store_mtime(_ACTIVE_UNIVERSE),
                   _pairs.reform_boundary())
            if key != last:
                t = _time.perf_counter()
                took = _warm_up() or {}
                last = key
                parts = ", ".join(f"{k} {v:.0f}s" for k, v in took.items())
                print(f"[warm-up] {key[0]} ready in {_time.perf_counter() - t:.1f}s ({parts})",
                      file=_sys.stderr, flush=True)
        except Exception as exc:  # noqa: BLE001 — never kill the loop
            print(f"[warm-up] failed: {exc}", file=_sys.stderr, flush=True)
        _time.sleep(WARM_EVERY_SECONDS)


from contextlib import asynccontextmanager  # noqa: E402


@asynccontextmanager
async def _lifespan(_app):
    if _os.environ.get("SCREENER_NO_WARMUP", "") in ("", "0"):
        threading.Thread(target=_warm_loop, name="warm-up", daemon=True).start()
    yield


from . import envfile as _envfile  # noqa: E402
_envfile.load()          # ANTHROPIC_API_KEY etc. for the background service

app = FastAPI(title="NSE Text Screener", lifespan=_lifespan)

_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def _host_name(host: str) -> str:
    host = host.strip().lower()
    if host.startswith("["):                       # [::1]:8601
        return host[1:host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


@app.middleware("http")
async def _local_only(request, call_next):
    """Two checks for a server that has no login because it only listens
    on 127.0.0.1 (revamp plan, Deployment):

    * Host header must be one of config.ALLOWED_HOSTS, or a web page on
      another domain could rebind its DNS to 127.0.0.1 and read the app.
    * A state-changing request (POST/PUT/PATCH/DELETE) from a browser
      must come from this server's own pages: browsers mark cross-site
      requests with Origin and Sec-Fetch-Site, which pages can't forge.
      Requests without those headers (curl, scripts, tests) aren't from
      a browser page and pass. This does the job of a CSRF token without
      every form and fetch having to carry one."""
    host = request.headers.get("host", "")
    if _host_name(host) not in {h.lower() for h in config.ALLOWED_HOSTS}:
        return JSONResponse({"detail": [f"host {host!r} not allowed"]}, status_code=421)
    if request.method in _UNSAFE:
        origin = request.headers.get("origin")
        site = request.headers.get("sec-fetch-site")
        if site and site not in ("same-origin", "none"):
            return JSONResponse({"detail": ["cross-site request refused"]}, status_code=403)
        if origin and origin != "null":
            from urllib.parse import urlsplit
            if urlsplit(origin).netloc.lower() != host.lower():
                return JSONResponse({"detail": ["cross-origin request refused"]}, status_code=403)
        elif origin == "null":
            return JSONResponse({"detail": ["cross-origin request refused"]}, status_code=403)
    return await call_next(request)


# Keyed by universe_id (ROADMAP Item 15 Phase A) — every reader goes
# through `_load_state(universe_id)`, so a second universe's cache
# entry is a pure addition, not a plumbing change.
_state: dict[str, dict] = {}
_lock = threading.Lock()

# Single active universe for the whole server process (ROADMAP Item 15
# Phase A) — this is a local, single-user tool, not a multi-tenant
# service, so "which universe is the UI currently showing" is one
# process-wide selection rather than a per-request field threaded
# through every endpoint's request body. `POST /api/universe` changes
# it; every endpoint below reads the panels/universe/benchmark for
# whichever universe is currently active.
_ACTIVE_UNIVERSE = universes.DEFAULT_UNIVERSE


def _demo_forced() -> bool:
    """SCREENER_FORCE_DEMO=1 boots demo mode regardless of a local price
    store — for screenshots and demos against deterministic synthetic
    data instead of a real store that drifts every trading day."""
    return _os.environ.get("SCREENER_FORCE_DEMO", "") not in ("", "0")


def _store_mtime(universe_id: str) -> float | None:
    """mtime of the file a long-running server must watch for changes.
    None in demo mode (nothing on disk to watch) — kept distinct from
    any real mtime so a demo->live transition is also detected."""
    store = config.price_store(universe_id)
    return (store.stat().st_mtime
           if store.exists() and not _demo_forced() else None)


def _load_state(universe_id: str = universes.DEFAULT_UNIVERSE) -> dict:
    """Cached, but self-invalidating: a long-running server used to load
    panels once at startup and never notice `python -m screener.cli
    update` writing a fresh prices.parquet overnight, silently screening
    yesterday's data forever. Now every call compares the store's mtime
    against what was loaded and rebuilds on any change. One cache entry
    per universe_id (see `_state`'s docstring above)."""
    with _lock:
        mtime = _store_mtime(universe_id)
        cached = _state.get(universe_id)
        if cached and cached.get("_mtime") == mtime:
            return cached
        entry: dict = {}
        store = config.price_store(universe_id)
        if store.exists() and not _demo_forced():
            from . import backtest, cross_section, data_ingest, universe as uni_mod
            # only the date column: on a panel-cache hit (the usual case)
            # the full price store isn't needed at all, and on a miss
            # load_or_build reads it itself
            latest = storage.read_parquet(store, columns=["date"])["date"].max()
            # stale data is reported (status/health + UI banner), never
            # raised here: a store a week old must still load, replay and
            # show cohorts, and the UI's own update button must be reachable
            age_days, is_stale = data_ingest.staleness(latest)
            uni = uni_mod.fetch_universe(universe_id=universe_id)
            all_panels = panel_store.load_or_build(universe_id)
            entry.update(
                mode="live",
                # screening/ranking/sizing/pairs: current members only;
                # cohorts, charts, watchlist: every symbol in the store
                panels=panel_store.current_members(all_panels, uni),
                # backtests and past-dated screens: members as of each date
                panels_pit=panel_store.point_in_time(all_panels, uni),
                panels_all=all_panels,
                universe=uni,
                benchmark=data_ingest.load_benchmark(universe_id),
                as_of=str(latest.date()),
                stale=is_stale, age_days=age_days,
                _mtime=mtime,
            )
            # All keyed by id(panels) — a GC-reused id could otherwise serve
            # stale ranks/baselines/dates after a rebuild.
            cross_section._CACHE.clear()
            memo.clear()
            cohort_perf._PERF_CACHE.clear()
            cohorts_mod._LIST_CACHE.clear()
            backtest._BASELINE_CACHE.clear()
            backtest._DAILY_BASELINE_CACHE.clear()
            backtest._COMMON_DATES_CACHE.clear()
        else:
            from . import demo
            memo.clear()
            panels, uni, bench = demo.build_demo()
            entry.update(mode="demo", panels=panels, panels_all=panels,
                         panels_pit=panels,
                         universe=uni,
                         benchmark=bench,
                         as_of=str(panels["STEADY"].index[-1].date()),
                         _mtime=None)
        entry.setdefault("stale", False)
        entry.setdefault("age_days", 0)
        entry["universe_id"] = universe_id
        _state[universe_id] = entry
        return entry


class ParseIn(BaseModel):
    query: str


class ScreenIn(BaseModel):
    spec: dict


class ChartIn(BaseModel):
    symbol: str
    spec: dict


# The original vanilla-JS interface (web/index.html, app.js, app.css) was
# retired on 2026-12-19: the React dashboard at /app does everything it
# did. Old URLs and bookmarks redirect to the matching dashboard page.
_OLD_PAGES = {"/": "", "/recent": "#/today", "/dashboard": "#/today",
              "/my-screens": "#/screens", "/watchlist": "#/watchlist",
              "/cohorts": "#/cohorts", "/pairs": "#/pairs"}


def _redirect_to(target: str):
    from fastapi.responses import RedirectResponse

    def redirect():
        return RedirectResponse(target, status_code=307)
    return redirect


for _path, _hash in _OLD_PAGES.items():
    app.add_api_route(_path, _redirect_to(f"/app/{_hash}"), methods=["GET"],
                      include_in_schema=False)


@app.get("/api/status")
def status():
    st = _load_state(_ACTIVE_UNIVERSE)
    return {"mode": st["mode"], "as_of": st["as_of"],
            "stale": st["stale"], "age_days": st["age_days"],
            "max_staleness_days": config.MAX_STALENESS_DAYS,
            "universe_size": len(st["panels"]),
            "history_years": config.HISTORY_YEARS,
            "universe_id": st["universe_id"],
            "universe_name": universes.get(st["universe_id"]).name}


@app.get("/api/universes")
def universes_list():
    """Registered universes for the webapp's selector (ROADMAP Item 15
    Phase A) — `active` marks the one every other endpoint currently
    reads from."""
    return [{"id": u.id, "name": u.name, "active": u.id == _ACTIVE_UNIVERSE}
           for u in universes.UNIVERSES.values()]


def activate_universe(universe_id: str) -> dict:
    """Make `universe_id` the one every endpoint reads, and drop the other
    universes' loaded panels: NSE Full's indicators alone are several
    hundred MB, so holding every universe at once would only cost memory
    (switching back reloads from the panel cache in seconds)."""
    global _ACTIVE_UNIVERSE
    _ACTIVE_UNIVERSE = universe_id
    with _lock:
        for uid in [u for u in _state if u != universe_id]:
            del _state[uid]
        memo.clear()            # it holds references to the dropped panels
    return _load_state(universe_id)


class UniverseIn(BaseModel):
    id: str


@app.post("/api/universe")
def set_active_universe(body: UniverseIn):
    """Switches which universe every subsequent request reads from —
    a process-wide selection, not per-request (see `_ACTIVE_UNIVERSE`'s
    docstring above)."""
    if body.id not in universes.UNIVERSES:
        return JSONResponse(
            {"error": f"unknown universe {body.id!r}; must be one of "
                      f"{sorted(universes.UNIVERSES)}"},
            status_code=422)
    st = activate_universe(body.id)
    return {"active": _ACTIVE_UNIVERSE, "mode": st["mode"],
           "as_of": st["as_of"], "universe_size": len(st["panels"])}


def _data_version() -> str | None:
    """Which data a result came from (screener/data_version.py)."""
    try:
        from . import data_version
        return data_version.current_id(_ACTIVE_UNIVERSE)
    except Exception:  # noqa: BLE001 — never fail a request over a label
        return None


def _git_version() -> str:
    import subprocess
    try:
        out = subprocess.run(
            ["git", "describe", "--always", "--dirty"],
            cwd=config.ROOT, capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001 — a health probe must never raise
        return "unknown"


@app.get("/api/health")
def health():
    """Cheap JSON for cron/uptime monitoring — the nightly pipeline
    curls this after `update` to confirm the server actually picked up
    the fresh store (the P0 stale-server fix, verified live)."""
    st = _load_state(_ACTIVE_UNIVERSE)
    mtime = st.get("_mtime")
    return {
        "mode": st["mode"],
        "as_of": st["as_of"],
        "stale": st["stale"],
        "age_days": st["age_days"],
        "store_mtime": (pd.Timestamp(mtime, unit="s").isoformat()
                        if mtime else None),
        "panel_count": len(st["panels"]),
        "benchmark_present": st["benchmark"] is not None,
        "log_writable": _os.access(config.DATA_DIR, _os.W_OK)
                       if config.DATA_DIR.exists() else False,
        "version": _git_version(),
        "config_hash": config.config_hash(),
                "data_version": _data_version(),
    }


# ---------------------------------------------------------------- data update (ROADMAP Item 30)
# Before this, keeping the store fresh meant shelling out to `python -m
# screener.cli update` yourself — easy to forget on a day you only
# wanted to open the UI. An incremental update can take anywhere from
# ~30s (nifty500) to several minutes (nse_full) depending on yfinance
# throughput: far too long to hold open inside one HTTP request, so it
# runs in a background thread with its own lock/state dict that
# `GET /api/data/update` polls — `_load_state`'s own mtime check (see
# its docstring) picks up the fresh store automatically on the next
# read once the thread finishes, with nothing here needing to
# invalidate the webapp's own cache.
_update_lock = threading.Lock()
_update_state: dict = {"running": False, "started_at": None,
                      "finished_at": None, "result": None, "error": None}


def _run_data_update(universe_id: str) -> None:
    import datetime as _dt
    from . import data_ingest, panel_store, universe as uni_mod
    try:
        # same cross-process lock as the CLI's writers (see cli.main):
        # if the daily job is mid-update, say so instead of interleaving
        with storage.file_lock("data-update"):
            uni = uni_mod.fetch_universe(universe_id=universe_id, max_age_days=1)
            prices, report = data_ingest.update_all(uni, universe_id=universe_id)
            panel_store.write_through(universe_id, prices)
        with _update_lock:
            _update_state.update(
                running=False, error=None,
                finished_at=_dt.datetime.now().isoformat(),
                result={"as_of": report["as_of"],
                        "symbols": int(prices.loc[prices["symbol"].isin(
                            uni["symbol"]), "symbol"].nunique()),
                        "message": data_ingest.describe_update(report),
                        "incomplete": bool(report["still_missing"])})
    except Exception as exc:  # noqa: BLE001 — surfaced to the UI, never raised here
        with _update_lock:
            _update_state.update(running=False, error=str(exc),
                                 finished_at=_dt.datetime.now().isoformat())


@app.post("/api/data/update")
def start_data_update():
    """Same incremental refresh `python -m screener.cli update` runs,
    triggered from the UI. Demo mode has no real store to refresh, and
    a universe that's never been backfilled needs the one-time, much
    longer `backfill` instead — left to the CLI per README, not wired
    up here."""
    if _demo_forced():
        return JSONResponse(
            {"error": "demo mode has no real price store to update"},
            status_code=409)
    if not config.price_store(_ACTIVE_UNIVERSE).exists():
        return JSONResponse(
            {"error": "no price store yet for this universe — run "
                      "`python -m screener.cli backfill` first"},
            status_code=409)
    with _update_lock:
        if _update_state["running"]:
            return JSONResponse({"error": "an update is already running"},
                               status_code=409)
        import datetime as _dt
        _update_state.update(running=True, error=None, result=None,
                            started_at=_dt.datetime.now().isoformat())
    threading.Thread(target=_run_data_update, args=(_ACTIVE_UNIVERSE,),
                     daemon=True).start()
    return {"started": True}


@app.get("/api/data/update")
def data_update_status():
    with _update_lock:
        return dict(_update_state)


@app.get("/api/presets")
def presets_list():
    from . import presets
    # T1 evidence protocol: archived presets are excluded from
    # discovery by default (still reachable by id via presets.get(),
    # so an old saved dashboard selection doesn't 404 — see
    # presets.active_presets()'s own docstring).
    return [{"id": p["id"], "name": p["name"], "group": p["group"],
             "description": p["description"], "spec": p["spec"],
             "english": dsl.describe(p["spec"]),
             "evidence": p.get("evidence"),
             "universes": p.get("universes"),
             "status": p.get("status")}
            for p in presets.active_presets()]


@app.post("/api/parse")
def parse(body: ParseIn):
    from . import parser
    try:
        spec, assumptions = parser.parse_with_assumptions(body.query)
    except dsl.DSLValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except KeyError:
        return JSONResponse(
            {"error": "ANTHROPIC_API_KEY not set — plain-English parsing "
                      "is unavailable. Use the JSON spec tab instead."},
            status_code=422)
    return {"spec": spec, "english": dsl.describe(spec),
            "assumptions": assumptions}


@app.post("/api/screen")
def screen(body: ScreenIn):
    try:
        spec = dsl.validate(body.spec)
    except dsl.DSLValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return _run_screen(spec)


def _run_screen(spec: dict) -> dict:
    """Everything /api/screen does for one already-validated spec —
    factored out so /api/screen_batch (ROADMAP Item 5) can run several
    presets without duplicating the matching/diffing/logging logic."""
    st = _load_state(_ACTIVE_UNIVERSE)
    as_of = spec.get("as_of", "latest")
    logic = spec.get("logic", "AND")
    matches, near_misses = [], []
    evaluated = liquidity_excluded = 0

    spec_h = dsl.spec_hash(spec)
    prior_run = _find_prior_run(spec_h)

    # today: the current list; a past date: the members on that date
    screen_panels = (st["panels"] if as_of in (None, "latest")
                     else panel_store.members_at(st.get("panels_pit", st["panels"]), as_of))
    sector_by_symbol, cap_tier_by_symbol, cross_section, breadth = (
        evaluator._cross_sectional_context(
            spec, screen_panels, st["universe"], as_of))

    for sym, panel in screen_panels.items():
        i = evaluator._row_at(panel, as_of)
        if i is None or i < 0:
            continue
        med_turnover = panel["turnover_cr"].iloc[
            max(0, i - 19): i + 1].median()
        if (st["mode"] == "live"
                and pd.notna(med_turnover)
                and med_turnover < config.liquidity_gate_cr(
                    st["universe_id"])):
            liquidity_excluded += 1
            continue
        evaluated += 1
        evidence = explain.explain_symbol(
            panel, spec, as_of, benchmark=st["benchmark"], symbol=sym,
            sector_by_symbol=sector_by_symbol, cross_section=cross_section,
            breadth=breadth, cap_tier_by_symbol=cap_tier_by_symbol)
        n_passed = sum(e["passed"] for e in evidence)
        matched = (n_passed == len(evidence) if logic == "AND"
                   else n_passed > 0)
        if not matched and not (logic == "AND"
                                and n_passed == len(evidence) - 1):
            continue

        last = panel.iloc[i]
        row = {
            "symbol": sym,
            "conditions_passed": n_passed,
            "conditions_total": len(evidence),
            "evidence": evidence,
            "metrics": {
                "close": _r(last["close"]),
                "pct_vs_ema50": _r(100 * (last["close"] / last["ema_50"] - 1))
                    if pd.notna(last["ema_50"]) else None,
                "rsi": _r(last["rsi"], 1),
                "adx": _r(last["adx"], 1),
                "vol_ratio": _r(last["vol_ratio"]),
                "atr_pct": _r(last["atr_pct"]),
                "ret_1m_pct": _r(last["roc_21"], 1),
                "ret_3m_pct": _r(last["roc_63"], 1),
                "pct_from_52w_high": _r(last["pct_from_52w_high"], 1),
                "turnover_cr": _r(med_turnover, 1),
            },
        }
        uni = st["universe"]
        meta = uni.loc[uni["symbol"] == sym]
        row["name"] = meta["name"].iloc[0] if len(meta) else sym
        row["industry"] = (meta["industry"].iloc[0]
                           if len(meta) and pd.notna(meta["industry"].iloc[0])
                           else "—")
        row["spark"] = _spark(panel, spec, evidence, i)
        row["flags"] = _data_quality_flags(panel, i, st["as_of"])
        (matches if matched else near_misses).append(row)

    matches.sort(key=lambda r: (r["metrics"]["ret_3m_pct"] is None,
                                -(r["metrics"]["ret_3m_pct"] or 0)))
    near_misses.sort(key=lambda r: -r["conditions_passed"])

    diff = _compute_diff(prior_run, matches, st, spec, as_of,
                         sector_by_symbol, cross_section, breadth,
                         cap_tier_by_symbol)

    _log_run(spec, st["as_of"] if as_of == "latest" else as_of,
             {"matched": len(matches), "evaluated": evaluated}, matches,
             spec_h, st["universe_id"])
    sector_warning = evaluator.sector_data_gap_warning(spec, st["universe"])
    cap_tier_warning = evaluator.cap_tier_data_gap_warning(spec, st["universe"])
    return {
        "english": dsl.describe(spec),
        "spec": spec,
        "as_of": st["as_of"] if as_of == "latest" else as_of,
        "mode": st["mode"],
        "warnings": [w for w in (sector_warning, cap_tier_warning) if w],
        "stats": {"universe": len(st["panels"]),
                  "liquidity_excluded": liquidity_excluded,
                  "evaluated": evaluated,
                  "matched": len(matches),
                  "near_misses": len(near_misses)},
        "matches": matches[:MAX_MATCHES],
        "near_misses": near_misses[:15],
        "diff": diff,
        "methodology": {
            "data": ("Synthetic demo data — run `python -m screener.cli "
                     "backfill` for live Nifty 500 prices"
                     if st["mode"] == "demo" else
                     ("NSE daily files (bhavcopy), adjusted for splits, "
                      "bonuses and demergers from NSE corporate actions"
                      if config.PRIMARY_SOURCE == "bhavcopy" else
                      "NSE daily bars via Yahoo Finance, split/bonus "
                      "adjusted") + f", {config.HISTORY_YEARS}y history; "
                     f"benchmark {data_ingest.benchmark_label()}"),
            "liquidity_gate": f"20-day median turnover ≥ "
                              f"₹{config.liquidity_gate_cr(st['universe_id'])} cr",
            "nan_policy": "any missing input ⇒ condition fails "
                          "(insufficient history never matches)",
            "config_hash": config.config_hash(),
                "data_version": _data_version(),
        },
    }


class ScreenBatchIn(BaseModel):
    preset_ids: list[str]


@app.post("/api/screen_batch")
def screen_batch(body: ScreenBatchIn):
    """Run N presets (built-in or "user:<id>" saved screens) in one
    call — the morning-view dashboard (ROADMAP Item 5): preset x
    (match count, top-3 symbols, new-since-last-run), without opening
    each one individually."""
    from . import presets as presets_mod
    user_by_id = {u["id"]: u for u in _load_user_presets()}

    rows = []
    for pid in body.preset_ids:
        try:
            if pid.startswith("user:"):
                u = user_by_id.get(pid[len("user:"):])
                if u is None:
                    raise KeyError(pid)
                name, spec = u["name"], dsl.validate(u["spec"])
            else:
                p = presets_mod.get(pid)
                name, spec = p["name"], dsl.validate(p["spec"])
        except (KeyError, dsl.DSLValidationError) as exc:
            rows.append({"preset_id": pid, "name": pid, "error": str(exc)})
            continue

        result = _run_screen(spec)
        rows.append({
            "preset_id": pid,
            "name": name,
            "as_of": result["as_of"],
            "matched": result["stats"]["matched"],
            "top3": [m["symbol"] for m in result["matches"][:3]],
            "new_since_last_run": (len(result["diff"]["new"])
                                   if result["diff"] else None),
        })
    return {"rows": rows}


class AllocateIn(BaseModel):
    symbols: list[str]
    capital: float
    method: str = "risk"
    risk_pct: float = 1.0
    max_positions: int = allocate.DEFAULT_MAX_POSITIONS
    max_position_pct: float = allocate.DEFAULT_MAX_POSITION_PCT
    sector_cap_pct: float = allocate.DEFAULT_SECTOR_CAP_PCT
    min_ticket: float = allocate.DEFAULT_MIN_TICKET
    as_of: str | None = None
    spec: dict | None = None  # the screen that produced `symbols`, for the log


ALLOCATION_LOG_FILE = config.DATA_DIR / "allocation_log.jsonl"


def _log_allocation(body: "AllocateIn", result: dict) -> None:
    """Sibling to screen_log.jsonl (ROADMAP Item 10) — kept as its own
    file rather than interleaved into screen_log.jsonl because the
    schemas genuinely differ (a position table, not a matched-symbol
    list) and verify.check_screen_log's required-keys check would
    otherwise have to special-case allocation entries. Same
    replay-guarantee spirit: spec hash (if the originating screen was
    passed) + every sizing parameter + the resulting table."""
    import json as _json
    import datetime as _dt
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(ALLOCATION_LOG_FILE, "a") as fh:
            fh.write(_json.dumps({
                "ts": _dt.datetime.now().isoformat(timespec="seconds"),
                "spec_hash": dsl.spec_hash(body.spec) if body.spec else None,
                "symbols": body.symbols, "capital": body.capital,
                "method": body.method, "risk_pct": body.risk_pct,
                "max_positions": body.max_positions,
                "max_position_pct": body.max_position_pct,
                "sector_cap_pct": body.sector_cap_pct,
                "min_ticket": body.min_ticket,
                "as_of": result.get("as_of"),
                "config_hash": config.config_hash(),
                "data_version": _data_version(),
                "positions": result["positions"],
                "summary": result["summary"],
            }) + "\n")
    except OSError:
        pass  # logging must never break an allocation response


@app.post("/api/allocate")
def allocate_endpoint(body: AllocateIn):
    """Turns a ranked symbol list + capital + risk tolerance into
    integer-share position sizes (ROADMAP Item 10) — a sizing
    calculator with documented methodology, not a recommendation
    engine. See allocate.py's module docstring and
    TECHNICAL_DESIGN.md §12d for the explicit non-goals (no MVO, no
    Kelly, no return forecasts, no auto-execution)."""
    st = _load_state(_ACTIVE_UNIVERSE)
    as_of = body.as_of or st["as_of"]
    try:
        result = allocate.allocate(
            body.symbols, st["panels"], st["universe"], body.capital,
            method=body.method, risk_pct=body.risk_pct,
            max_positions=body.max_positions,
            max_position_pct=body.max_position_pct,
            sector_cap_pct=body.sector_cap_pct,
            min_ticket=body.min_ticket, as_of=as_of)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    result["as_of"] = as_of
    result["disclaimer"] = (
        "This is a position-sizing calculator, not investment advice. "
        "It has no view on which stocks to buy — only on how much of "
        "each, given the capital, risk tolerance, and constraints you "
        "specified.")
    _log_allocation(body, result)
    return result


class BacktestIn(BaseModel):
    spec: dict
    horizons: list[int] = list(backtest.DEFAULT_HORIZONS)
    cooldown: int = backtest.DEFAULT_COOLDOWN
    cost_pct: float = backtest.DEFAULT_COST_PCT
    min_turnover_cr: float = config.MIN_MEDIAN_TURNOVER_CR
    stride: int = backtest.DEFAULT_STRIDE
    min_events: int = backtest.MIN_EVENTS
    hypothesis: str | None = None
    sensitivity: bool = True


BACKTEST_LOG_FILE = config.DATA_DIR / "backtest_log.jsonl"

# Schema versioning (ROADMAP Item 18 v1.0 hardening). 1: pre-Item-16
# entries (no `universe` field — unlike screen_log's equivalent gap,
# nothing ever defaulted this one on read; cohorts.scorecard()'s IS
# lookup just compared `e.get("universe")` directly, so a pre-Item-16
# entry silently matched nothing rather than being treated as
# nifty500. Same fix as screen_log's migration, applied here too.
BACKTEST_LOG_SCHEMA_VERSION = 2


def migrate_backtest_log_entry(e: dict) -> dict:
    version = e.get("schema_version", 1)
    if version < 2:
        e.setdefault("universe", universes.DEFAULT_UNIVERSE)
    e["schema_version"] = BACKTEST_LOG_SCHEMA_VERSION
    return e


def _log_backtest(body: "BacktestIn", result: dict,
                  universe_id: str = universes.DEFAULT_UNIVERSE) -> None:
    """Same replay-guarantee spirit as screen_log.jsonl/allocation_log.jsonl
    (ROADMAP Items 5/10): spec hash + every run parameter + hypothesis +
    the per-horizon summary (not the full per-event table — that alone
    can be thousands of rows; the summary is enough to see what a run
    concluded, and screen_log already has the spec's match history).
    `universe_id` (ROADMAP Item 16) matters here specifically: the
    cohort scorecard looks up the most recent backtest for a spec_hash
    as its in-sample comparison, and the same spec_hash can legitimately
    run on more than one universe — without this field that lookup
    could silently pair an nse_full cohort with a nifty500 backtest."""
    import json as _json
    import datetime as _dt
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(BACKTEST_LOG_FILE, "a") as fh:
            fh.write(_json.dumps({
                "ts": _dt.datetime.now().isoformat(timespec="seconds"),
                "spec_hash": result["spec_hash"], "english": result["english"],
                "universe": universe_id,
                "hypothesis": body.hypothesis, "cooldown": body.cooldown,
                "cost_pct": body.cost_pct,
                "min_turnover_cr": body.min_turnover_cr,
                "stride": body.stride,
                "n_symbols": result["n_symbols"],
                "n_events_total": result["n_events_total"],
                "horizons": result["horizons"],
                "config_hash": config.config_hash(),
                "data_version": _data_version(),
                "schema_version": BACKTEST_LOG_SCHEMA_VERSION,
            }) + "\n")
    except OSError:
        pass  # logging must never break a backtest response


@app.post("/api/backtest")
def backtest_endpoint(body: BacktestIn):
    """Event-study backtest for a DSL spec (ROADMAP Item 14) — an edge
    detector for filters, not a portfolio simulator. See
    screener/backtest.py's module docstring and TECHNICAL_DESIGN.md
    for the locked methodology (cooldown dedup, entry at open[t+1],
    same-date universe baseline, gross/net costs, block-bootstrap
    stats, <30-event suppression, one-at-a-time sensitivity grid,
    survivorship caveat on every response)."""
    try:
        spec = dsl.validate(body.spec)
    except dsl.DSLValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    if not body.horizons:
        return JSONResponse({"error": "horizons must be non-empty"},
                           status_code=422)

    st = _load_state(_ACTIVE_UNIVERSE)
    result = backtest.backtest_spec(
        st.get("panels_pit", st["panels"]), st["universe"], spec,
        horizons=tuple(body.horizons), cooldown=body.cooldown,
        cost_pct=body.cost_pct, min_turnover_cr=body.min_turnover_cr,
        stride=body.stride, min_events=body.min_events,
        hypothesis=body.hypothesis, benchmark=st["benchmark"],
        sensitivity=body.sensitivity,
        survivorship_note=universes.get(st["universe_id"]).survivorship_note)
    result["horizons"] = {str(h): v for h, v in result["horizons"].items()}
    result["mode"] = st["mode"]
    sector_warning = evaluator.sector_data_gap_warning(spec, st["universe"])
    cap_tier_warning = evaluator.cap_tier_data_gap_warning(spec, st["universe"])
    result["warnings"] = [w for w in (sector_warning, cap_tier_warning) if w]
    _log_backtest(body, result, st["universe_id"])
    return result


class CohortCreateIn(BaseModel):
    spec: dict
    symbols: list[str] | None = None    # "track these matches" (equal weight)
    positions: list[dict] | None = None  # "track this portfolio" (allocate()
                                         # positions — each needs symbol+value)
    method: str = "equal"                # display label; ignored if symbols given
    notes: str = ""
    name: str = ""                       # short user-facing label — the
                                         # generated cohort_id isn't something
                                         # a person can track a dozen of by eye
    as_of: str | None = None            # ROADMAP Item 17: replay cohort if
                                         # given; mode is derived server-side
                                         # from this alone — deliberately no
                                         # `mode` field on this model, so a
                                         # caller cannot pass one to override it


class CohortRenameIn(BaseModel):
    name: str


def _attach_current(cohort: dict, panels: dict) -> dict:
    """A response-shaping helper, not a stored field: `current` is
    recomputed fresh on every read (never frozen, never persisted) —
    see cohorts.current_snapshot's docstring. `survivorship_note`
    (ROADMAP Item 17) is attached the same way for replay cohorts —
    static given `mode`, so no reason to store it on every record."""
    out = dict(cohort)
    out["current"] = cohorts_mod.current_snapshot(cohort, panels)
    if cohort["mode"] == cohorts_mod.MODE_REPLAY:
        out["survivorship_note"] = cohorts_mod.REPLAY_SURVIVORSHIP_NOTE
    return out


@app.post("/api/cohorts")
def create_cohort_endpoint(body: CohortCreateIn):
    """Freeze a cohort of matches (or a sized allocation) for
    walk-forward out-of-sample tracking (ROADMAP Item 16) — the
    complement to the backtester's in-sample event study. See
    screener/cohorts.py's module docstring for the full methodology
    (entry convention, milestone freezing, survivorship-free-by-
    construction, IS-vs-OOS scorecard)."""
    try:
        spec = dsl.validate(body.spec)
    except dsl.DSLValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    if bool(body.symbols) == bool(body.positions):
        return JSONResponse(
            {"error": "provide exactly one of symbols or positions"},
            status_code=422)
    try:
        if body.positions:
            weights = cohorts_mod.weights_from_positions(
                body.positions, body.method)
            symbols = [p["symbol"] for p in body.positions]
        else:
            weights = cohorts_mod.weights_from_symbols(body.symbols)
            symbols = body.symbols
        st = _load_state(_ACTIVE_UNIVERSE)
        cohort = cohorts_mod.create_cohort(
            universe_id=_ACTIVE_UNIVERSE, spec=spec, symbols=symbols,
            weights=weights, notes=body.notes, name=body.name,
            as_of=body.as_of, panels=st["panels_all"])
    except (ValueError, dsl.DSLValidationError, KeyError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return cohort


@app.put("/api/cohorts/{cohort_id}/name")
def rename_cohort_endpoint(cohort_id: str, body: CohortRenameIn):
    cohort = cohorts_mod.rename_cohort(_ACTIVE_UNIVERSE, cohort_id,
                                       body.name)
    if cohort is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return cohort


@app.get("/api/cohorts")
def list_cohorts_endpoint(spec_hash: str | None = None):
    st = _load_state(_ACTIVE_UNIVERSE)
    cohorts_list = cohorts_mod.list_cohorts(
        _ACTIVE_UNIVERSE, st["panels_all"],
        config.liquidity_gate_cr(_ACTIVE_UNIVERSE), spec_hash=spec_hash)
    return [_attach_current(c, st["panels_all"]) for c in cohorts_list]


@app.get("/api/cohorts/{cohort_id}")
def get_cohort_endpoint(cohort_id: str):
    st = _load_state(_ACTIVE_UNIVERSE)
    cohort = cohorts_mod.get_cohort(
        _ACTIVE_UNIVERSE, cohort_id, st["panels_all"],
        config.liquidity_gate_cr(_ACTIVE_UNIVERSE))
    if cohort is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return _attach_current(cohort, st["panels_all"])


@app.delete("/api/cohorts/{cohort_id}")
def delete_cohort_endpoint(cohort_id: str, reason: str | None = None):
    """Two-tier removal (see cohorts.delete_cohort): replay/pending
    cohorts hard-delete; forward cohorts past entry require `reason`
    and are tombstoned — hidden but counted by the scorecard, so the
    OOS track record can't be quietly curated. Confirmation UX lives
    in the UI, which asks (and collects the reason) before calling."""
    result = cohorts_mod.delete_cohort(_ACTIVE_UNIVERSE, cohort_id,
                                       reason=reason)
    if result["error"] and not result["removed"]:
        return JSONResponse(result, status_code=400)
    return result


@app.get("/api/scorecard/{spec_hash}")
def scorecard_endpoint(spec_hash: str):
    st = _load_state(_ACTIVE_UNIVERSE)
    log_entries = []
    if BACKTEST_LOG_FILE.exists():
        import json as _json
        log_entries = [migrate_backtest_log_entry(_json.loads(l)) for l in
                       BACKTEST_LOG_FILE.read_text().strip().splitlines()
                       if l]
    return cohorts_mod.scorecard(
        _ACTIVE_UNIVERSE, spec_hash, st["panels_all"],
        config.liquidity_gate_cr(_ACTIVE_UNIVERSE),
        backtest_log_entries=log_entries)


def _pairs_setup():
    """Shared setup for every /api/pairs* endpoint — 422s cleanly (not
    a 500 stack trace) on a universe with no sector data, the one thing
    pairs formation structurally needs (ROADMAP Item 21)."""
    from . import pairs as pairs_mod, universe as universe_mod
    if _ACTIVE_UNIVERSE not in pairs_mod.SUPPORTED_UNIVERSES:
        return None, None, None, JSONResponse(
            {"error": f"pairs discovery needs sector/industry data, only "
                     f"present on {pairs_mod.SUPPORTED_UNIVERSES!r} today "
                     f"— active universe is {_ACTIVE_UNIVERSE!r}"},
            status_code=422)
    st = _load_state(_ACTIVE_UNIVERSE)
    uni = universe_mod.fetch_universe(universe_id=_ACTIVE_UNIVERSE)
    fno = universe_mod.fetch_fno_eligible()
    return st, uni, fno, None


@app.get("/api/pairs")
def pairs_list():
    from . import pairs as pairs_mod
    st, uni, fno, err = _pairs_setup()
    if err:
        return err
    formed = pairs_mod.load_or_form(
        _ACTIVE_UNIVERSE, st["panels"], uni,
        config.liquidity_gate_cr(_ACTIVE_UNIVERSE), fno)
    return {"n_pairs": len(formed),
           "pairs": [pairs_mod.pair_evidence(r) for r in
                     formed.to_dict("records")]}


@app.get("/api/pairs/screen")
def pairs_screen(method: str = "distance", entry_z: float = 2.0):
    from . import pairs as pairs_mod
    st, uni, fno, err = _pairs_setup()
    if err:
        return err
    formed = pairs_mod.load_or_form(
        _ACTIVE_UNIVERSE, st["panels"], uni,
        config.liquidity_gate_cr(_ACTIVE_UNIVERSE), fno)
    ranked = pairs_mod.rank_pairs(formed, method=method)
    screened = pairs_mod.screen_pairs(ranked, st["panels"], entry_z=entry_z)
    _log_pairs_run(_ACTIVE_UNIVERSE, method, entry_z, st["as_of"], screened)
    return {"n_signals": len(screened),
           "pairs": [pairs_mod.pair_evidence(r) for r in
                     screened.to_dict("records")]}


@app.get("/api/pairs/spread")
def pairs_spread(short: str, long: str):
    """Spread series (+ frozen formation mean/±2σ bands) for one pair's
    sparkline — the SAME generic {dates, close, low, high, levels}
    shape the existing evidence sparkline/chart renderer already
    consumes (web/app.js's spark()), so no new client-side chart code
    is needed."""
    from . import pairs as pairs_mod
    st, uni, fno, err = _pairs_setup()
    if err:
        return err
    formed = pairs_mod.load_or_form(
        _ACTIVE_UNIVERSE, st["panels"], uni,
        config.liquidity_gate_cr(_ACTIVE_UNIVERSE), fno)
    row = formed[(formed["short_leg"] == short) & (formed["long_leg"] == long)]
    if row.empty:
        return JSONResponse({"error": "no such formed pair"}, status_code=404)
    r = row.iloc[0]
    panels = st["panels"]
    if short not in panels or long not in panels:
        return JSONResponse({"error": "symbol not in active panels"},
                            status_code=404)
    common = panels[short].index.intersection(panels[long].index)
    tail = common[-min(len(common), config.SPARK_BARS * 2):]
    spread = pairs_mod.spread_series(r, panels[short].loc[tail, "close"],
                                     panels[long].loc[tail, "close"])
    mean, std = r["spread_mean"], r["spread_std"]
    return {
        "dates": [str(d.date()) for d in tail],
        "close": [round(float(v), 4) for v in spread],
        "low": [round(float(v), 4) for v in spread],
        "high": [round(float(v), 4) for v in spread],
        "series": {}, "levels": {
            "mean": round(float(mean), 4),
            "+2σ": round(float(mean + 2 * std), 4),
            "-2σ": round(float(mean - 2 * std), 4),
        },
    }


@app.get("/api/cohorts/{cohort_id}/performance")
def cohort_performance_endpoint(cohort_id: str, end: str | None = None):
    """The ROADMAP Item 17 performance panel — cumulative return, excess
    vs. baseline/Nifty, vol, max drawdown, hit rates, contributors, and
    an equity curve for one cohort's window (entry_date -> `end`,
    default latest bar). Same engine for forward and replay cohorts;
    `end` lets a forward cohort be evaluated to an earlier point too,
    not just replay ones."""
    st = _load_state(_ACTIVE_UNIVERSE)
    cohort = cohorts_mod.get_cohort(
        _ACTIVE_UNIVERSE, cohort_id, st["panels_all"],
        config.liquidity_gate_cr(_ACTIVE_UNIVERSE))
    if cohort is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    perf = cohort_perf.evaluate_performance(
        cohort, st["panels_all"], list(st["panels_all"].keys()),
        config.liquidity_gate_cr(_ACTIVE_UNIVERSE), end_date=end,
        benchmark=st.get("benchmark"))
    if perf is None:
        return JSONResponse(
            {"error": "no evaluable window yet (cohort pending, or end "
                      "resolves before entry+1)"}, status_code=422)
    return perf


@app.post("/api/chart")
def chart(body: ChartIn):
    """Full modal chart data for one symbol (ROADMAP Item 5) — lazily
    fetched on click rather than embedded in every match, since 250
    bars of OHLCV per row would bloat the main /api/screen payload."""
    try:
        spec = dsl.validate(body.spec)
    except dsl.DSLValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)

    st = _load_state(_ACTIVE_UNIVERSE)
    panel = st["panels_all"].get(body.symbol)
    if panel is None:
        return JSONResponse(
            {"error": f"unknown symbol {body.symbol!r}"}, status_code=404)

    as_of = spec.get("as_of", "latest")
    i = evaluator._row_at(panel, as_of)
    if i is None:
        return JSONResponse(
            {"error": "no data as of this date"}, status_code=422)

    sector_by_symbol, cap_tier_by_symbol, cross_section, breadth = (
        evaluator._cross_sectional_context(
            spec, st["panels"], st["universe"], as_of))
    evidence = explain.explain_symbol(
        panel, spec, as_of, benchmark=st["benchmark"], symbol=body.symbol,
        sector_by_symbol=sector_by_symbol, cap_tier_by_symbol=cap_tier_by_symbol,
        cross_section=cross_section, breadth=breadth)
    return _chart_payload(panel, spec, evidence, i)


def _r(x, nd=2):
    return None if x is None or pd.isna(x) else round(float(x), nd)


_PLOTTABLE = {"ema_10", "ema_20", "ema_50", "ema_100", "ema_200",
              "sma_20", "sma_50", "sma_150", "sma_200", "bb_upper",
              "bb_lower", "high_52w", "low_52w"}
_LEVEL_KEYS = ("support", "resistance", "level")
# Overridable via data/config_local.toml (ROADMAP Item 6) — aliased here
# since they're referenced throughout this module.
SPARK_BARS = config.SPARK_BARS
# Cap how many match cards the payload carries — stats.matched still
# reports the true total, so a loose filter's size is never hidden,
# just not rendered as hundreds of DOM cards.
MAX_MATCHES = config.MAX_MATCHES


def _referenced_fields(spec: dict) -> set[str]:
    """Every plottable field a spec's conditions reference — shared by
    the inline spark and the full chart modal, so both overlay exactly
    what the conditions looked at."""
    fields: set[str] = set()
    for c in spec["conditions"]:
        if c.get("timeframe") == "weekly":
            continue  # daily chart; weekly overlays would mislead
        for k in ("left", "right", "ref", "ma", "fast", "slow", "field"):
            v = c.get(k)
            if isinstance(v, str) and v in _PLOTTABLE:
                fields.add(v)
    return fields


def _evidence_levels(evidence: list[dict]) -> dict:
    levels = {}
    for e in evidence:
        for k in _LEVEL_KEYS:
            if e["values"].get(k) is not None:
                levels[k] = e["values"][k]
    return levels


def _spark(panel: pd.DataFrame, spec: dict, evidence: list[dict],
           i: int) -> dict:
    """Last SPARK_BARS bars up to the as-of row, plus every series the
    spec references and every horizontal level the evidence produced —
    so the mini-chart shows exactly what the conditions looked at."""
    lo = max(0, i - SPARK_BARS + 1)
    win = panel.iloc[lo: i + 1]
    fields = _referenced_fields(spec)
    return {
        "dates": [d.strftime("%Y-%m-%d") for d in win.index],
        "close": [_r(v) for v in win["close"]],
        "low": [_r(v) for v in win["low"]],
        "high": [_r(v) for v in win["high"]],
        "series": {f: [_r(v) for v in win[f]] for f in sorted(fields)},
        "levels": _evidence_levels(evidence),
    }


CHART_BARS = 250


def _chart_payload(panel: pd.DataFrame, spec: dict, evidence: list[dict],
                   i: int) -> dict:
    """Full modal chart data (ROADMAP Item 5): CHART_BARS bars with
    open/high/low/close/volume for candlesticks, the same
    spec-referenced overlays and evidence levels as the inline spark,
    just a bigger window."""
    lo = max(0, i - CHART_BARS + 1)
    win = panel.iloc[lo: i + 1]
    fields = _referenced_fields(spec)
    return {
        "dates": [d.strftime("%Y-%m-%d") for d in win.index],
        "open": [_r(v) for v in win["open"]],
        "high": [_r(v) for v in win["high"]],
        "low": [_r(v) for v in win["low"]],
        "close": [_r(v) for v in win["close"]],
        "volume": [_r(v, 0) for v in win["volume"]],
        "series": {f: [_r(v) for v in win[f]] for f in sorted(fields)},
        "levels": _evidence_levels(evidence),
    }


MIN_RELIABLE_BARS = 250  # below this, long-lookback indicators (EMA200,
                        # 52-week high/low) are built on insufficient history


def _data_quality_flags(panel: pd.DataFrame, i: int, store_as_of: str
                        ) -> list[dict]:
    """Per-symbol data-quality flags surfaced directly on match cards —
    the same signals `verify`'s adjustment smell test and coverage
    checks look for, but scoped to one symbol and shown where a user is
    actually looking, not buried in a separate CLI report."""
    flags = []
    win = panel.iloc[max(0, i - SPARK_BARS + 1): i + 1]
    # a jump across a missing bar is still a jump: compare with the
    # last real close (explicit, so pandas 2 and 3 agree)
    jumps = win["close"].ffill().pct_change(fill_method=None).abs()
    if (jumps > 0.40).any():
        d = jumps.idxmax()
        flags.append({"code": "jump", "reason":
                     f"single-day move >40% on {d.date()} within the "
                     "chart window — possible unadjusted split/demerger; "
                     "levels may straddle a gap"})
    if i + 1 < MIN_RELIABLE_BARS:
        flags.append({"code": "thin_history", "reason":
                     f"only {i + 1} bars of history as of this date — "
                     "long-lookback indicators (EMA200, 52-week high/low) "
                     "may be unreliable"})
    last_bar = panel.index[-1]
    if store_as_of and last_bar < pd.Timestamp(store_as_of):
        flags.append({"code": "stale", "reason":
                     f"last available bar is {last_bar.date()}, before "
                     f"the store's latest ({store_as_of}) — possibly "
                     "suspended or delisted"})
    return flags


def _compute_diff(prior_run: dict | None, matches: list, st: dict,
                  spec: dict, as_of: str, sector_by_symbol, cross_section,
                  breadth=None, cap_tier_by_symbol=None) -> dict | None:
    """"What changed since last run" (ROADMAP Item 5): symbols new to
    the match set, and symbols that dropped out — re-explained against
    *current* data so the UI can show exactly which condition now
    fails, not just that the symbol vanished."""
    if prior_run is None:
        return None
    prior_matched = set(prior_run.get("matched", []))
    current_matched = {m["symbol"] for m in matches}
    new_syms = sorted(current_matched - prior_matched)
    dropped_syms = sorted(prior_matched - current_matched)

    dropped_detail = []
    for sym in dropped_syms:
        panel = st["panels"].get(sym)
        if panel is None:
            dropped_detail.append({"symbol": sym,
                                   "reason": "no longer in the universe"})
            continue
        i = evaluator._row_at(panel, as_of)
        if i is None:
            dropped_detail.append({"symbol": sym,
                                   "reason": "no data as of this date"})
            continue
        ev = explain.explain_symbol(
            panel, spec, as_of, benchmark=st["benchmark"], symbol=sym,
            sector_by_symbol=sector_by_symbol, cross_section=cross_section,
            breadth=breadth, cap_tier_by_symbol=cap_tier_by_symbol)
        failing = [e["description"] for e in ev if not e["passed"]]
        dropped_detail.append({
            "symbol": sym,
            "reason": (f"now fails: {', '.join(failing)}" if failing
                      else "no longer evaluated (e.g. liquidity gate)"),
        })

    return {"prior_run_ts": prior_run.get("ts"), "new": new_syms,
           "dropped": dropped_detail}


LOG_FILE = config.DATA_DIR / "screen_log.jsonl"
ROTATED_LOG_FILE = config.DATA_DIR / "screen_log.rotated.jsonl"
MAX_LOG_LINES = 5000

# Schema versioning (ROADMAP Item 18 v1.0 hardening). 1: pre-Item-15
# entries (no `universe` field). The next format change is a new
# `if version < N` block here, not a new .setdefault() at another
# read site — screen_log is read from webapp's own /api/log endpoint
# and from cli.py's verify/log/cohort-create commands, and before this
# only the webapp endpoint actually defaulted the field; cli.py's own
# `--from-last-screen` path compared `e.get("universe")` directly,
# which silently treated a pre-Item-15 entry as belonging to no
# universe rather than nifty500 — a real, if minor, inconsistency this
# migration function closes by being the one place both callers use.
SCREEN_LOG_SCHEMA_VERSION = 2


def migrate_screen_log_entry(e: dict) -> dict:
    version = e.get("schema_version", 1)
    if version < 2:
        e.setdefault("universe", universes.DEFAULT_UNIVERSE)
    e["schema_version"] = SCREEN_LOG_SCHEMA_VERSION
    return e


def _rotate_log_if_needed() -> None:
    """Size-capped rotation: once the active log exceeds MAX_LOG_LINES,
    the oldest entries move into the rotated archive so a long-running
    server's log can't grow forever, without discarding history
    outright — `verify` checks both files."""
    if not LOG_FILE.exists():
        return
    lines = LOG_FILE.read_text().splitlines()
    if len(lines) <= MAX_LOG_LINES:
        return
    overflow = len(lines) - MAX_LOG_LINES
    old, keep = lines[:overflow], lines[overflow:]
    with open(ROTATED_LOG_FILE, "a") as fh:
        fh.write("\n".join(old) + "\n")
    storage.write_jsonl_atomic(LOG_FILE, keep)


def _find_prior_run(spec_h: str) -> dict | None:
    """Most recent screen_log entry with the same spec_hash — i.e. the
    same screen criteria run before, regardless of as_of — used for
    screen diffing ("what changed since last run", ROADMAP Item 5).
    Only checks the active log; missing a diff across a rotation
    boundary is an acceptable trade-off for a feature about "since
    yesterday", not deep history."""
    import json as _json
    if not LOG_FILE.exists():
        return None
    for line in reversed(LOG_FILE.read_text().strip().splitlines()):
        try:
            entry = _json.loads(line)
        except _json.JSONDecodeError:
            continue
        if entry.get("spec_hash") == spec_h:
            return entry
    return None


def _log_run(spec: dict, as_of: str, stats: dict, matches: list,
             spec_h: str,
             universe_id: str = universes.DEFAULT_UNIVERSE) -> None:
    """Append-only replay trail: spec + data date fully determine results.
    `universe_id` (ROADMAP Item 15 Phase A) — every entry from here on
    records which universe it ran against; entries written before this
    field existed are defaulted to nifty500 on read, not backfilled."""
    import json as _json
    import datetime as _dt
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a") as fh:
            fh.write(_json.dumps({
                "ts": _dt.datetime.now().isoformat(timespec="seconds"),
                "as_of": as_of, "spec": spec, "english": dsl.describe(spec),
                "stats": stats, "config_hash": config.config_hash(),
                "data_version": _data_version(),
                "spec_hash": spec_h, "universe": universe_id,
                "matched": [m["symbol"] for m in matches],
                "schema_version": SCREEN_LOG_SCHEMA_VERSION,
            }) + "\n")
        _rotate_log_if_needed()
    except OSError:
        pass  # logging must never break a screen


@app.get("/api/log")
def screen_log(limit: int = 20):
    import json as _json
    if not LOG_FILE.exists():
        return []
    lines = LOG_FILE.read_text().strip().splitlines()[-limit:]
    return [migrate_screen_log_entry(_json.loads(l)) for l in reversed(lines)]


# ------------------------------------------------------------ pairs screen log
# Same replay-guarantee spirit as screen_log.jsonl (ROADMAP Item 21's own
# checklist item) — a separate file rather than interleaved into
# screen_log.jsonl because pairs screens have no DSL spec/spec_hash to key
# on; universe + method + entry_z + as_of fully determine the result
# instead (pairs formation and screen_pairs are both deterministic given
# those four inputs and the cached panel data).
PAIRS_LOG_FILE = config.DATA_DIR / "pairs_screen_log.jsonl"


def _log_pairs_run(universe_id: str, method: str, entry_z: float,
                   as_of: str, screened: "pd.DataFrame") -> None:
    """Append-only pairs-screen replay trail. Logging must never break a
    screen — same try/except-swallow contract as `_log_run` above."""
    import json as _json
    import datetime as _dt
    from . import pairs as pairs_mod
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(PAIRS_LOG_FILE, "a") as fh:
            fh.write(_json.dumps({
                "ts": _dt.datetime.now().isoformat(timespec="seconds"),
                "as_of": as_of, "universe": universe_id, "method": method,
                "entry_z": entry_z,
                "signals": [pairs_mod.pair_evidence(r) for r in
                           screened.to_dict("records")],
            }) + "\n")
    except OSError:
        pass  # logging must never break a screen


@app.get("/api/pairs/log")
def pairs_screen_log(limit: int = 20):
    import json as _json
    if not PAIRS_LOG_FILE.exists():
        return []
    lines = PAIRS_LOG_FILE.read_text().strip().splitlines()[-limit:]
    return [_json.loads(l) for l in reversed(lines)]


# ---------------------------------------------------------------- watchlist
# ROADMAP Item 5: star a match, track whether the tagged setup still holds.
WATCHLIST_FILE = config.DATA_DIR / "watchlist.jsonl"


class WatchlistIn(BaseModel):
    symbol: str
    spec: dict


@app.post("/api/watchlist")
def watchlist_add(body: WatchlistIn):
    import json as _json
    import datetime as _dt
    import uuid as _uuid
    try:
        spec = dsl.validate(body.spec)
    except dsl.DSLValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)

    st = _load_state(_ACTIVE_UNIVERSE)
    panel = st["panels_all"].get(body.symbol)
    if panel is None:
        return JSONResponse(
            {"error": f"unknown symbol {body.symbol!r}"}, status_code=404)
    as_of = spec.get("as_of", "latest")
    i = evaluator._row_at(panel, as_of)
    if i is None:
        return JSONResponse(
            {"error": "no data as of this date"}, status_code=422)

    entry = {
        "id": _uuid.uuid4().hex[:12],
        "ts": _dt.datetime.now().isoformat(timespec="seconds"),
        "symbol": body.symbol,
        "tagged_date": str(panel.index[i].date()),
        "spec": spec,
        "spec_hash": dsl.spec_hash(spec),
        "close_at_tag": round(float(panel["close"].iloc[i]), 2),
    }
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(WATCHLIST_FILE, "a") as fh:
            fh.write(_json.dumps(entry) + "\n")
    except OSError:
        return JSONResponse(
            {"error": "could not write watchlist"}, status_code=500)
    return entry


@app.get("/api/watchlist")
def watchlist_list():
    """Every tagged entry, re-evaluated against *today's* data: current
    close, % move since tag, and whether the originally-tagged spec
    still holds — signal-decay tracking, not just a static bookmark."""
    import json as _json
    if not WATCHLIST_FILE.exists():
        return []
    st = _load_state(_ACTIVE_UNIVERSE)
    out = []
    for line in WATCHLIST_FILE.read_text().strip().splitlines():
        if not line:
            continue
        entry = _json.loads(line)
        row = dict(entry)
        panel = st["panels_all"].get(entry["symbol"])
        if panel is None:
            row.update(current_close=None, move_pct=None, still_holds=None)
            out.append(row)
            continue
        i = evaluator._row_at(panel, "latest")
        current_close = float(panel["close"].iloc[i])
        if not entry.get("spec"):
            # added from the new dashboard's chart drawer, no screen
            row.update(current_close=round(current_close, 2),
                       move_pct=round(100 * (current_close
                                             / entry["close_at_tag"] - 1), 2),
                       still_holds=None)
            out.append(row)
            continue
        fresh_spec = {**entry["spec"], "as_of": "latest"}
        sector_by_symbol, cap_tier_by_symbol, cross_section, breadth = (
            evaluator._cross_sectional_context(
                fresh_spec, st["panels"], st["universe"], "latest"))
        still_holds = evaluator.evaluate_symbol(
            panel, fresh_spec, "latest", benchmark=st["benchmark"],
            symbol=entry["symbol"], sector_by_symbol=sector_by_symbol,
            cap_tier_by_symbol=cap_tier_by_symbol,
            cross_section=cross_section, breadth=breadth)
        row.update(
            current_close=round(current_close, 2),
            move_pct=round(100 * (current_close / entry["close_at_tag"]
                                  - 1), 2),
            still_holds=bool(still_holds),
        )
        out.append(row)
    out.sort(key=lambda r: r["ts"], reverse=True)
    return out


@app.delete("/api/watchlist/{item_id}")
def watchlist_remove(item_id: str):
    import json as _json
    if not WATCHLIST_FILE.exists():
        return {"removed": False}
    lines = WATCHLIST_FILE.read_text().strip().splitlines()
    kept = [ln for ln in lines if _json.loads(ln).get("id") != item_id]
    removed = len(kept) != len(lines)
    storage.write_jsonl_atomic(WATCHLIST_FILE, kept)
    return {"removed": removed}


# ---------------------------------------------------------------- saved custom screens
# ROADMAP Item 5: user-authored specs, validated identically to the
# built-in preset library (rejected on save, not discovered on run).
USER_PRESETS_FILE = config.DATA_DIR / "user_presets.json"


def _load_user_presets() -> list[dict]:
    import json as _json
    if not USER_PRESETS_FILE.exists():
        return []
    try:
        return _json.loads(USER_PRESETS_FILE.read_text())
    except _json.JSONDecodeError:
        # never let the next save overwrite an unreadable file: keep it
        # aside for recovery (and in the nightly backup) and start empty
        import sys as _sys
        import time as _time
        aside = USER_PRESETS_FILE.with_name(
            f"user_presets.corrupt-{_time.strftime('%Y%m%dT%H%M%S')}.json")
        USER_PRESETS_FILE.replace(aside)
        print(f"[presets] {USER_PRESETS_FILE.name} was unreadable; moved to "
              f"{aside.name}", file=_sys.stderr)
        return []


def _save_user_presets(items: list[dict]) -> None:
    storage.write_json_atomic(USER_PRESETS_FILE, items, indent=2)


class UserPresetIn(BaseModel):
    name: str
    notes: str = ""
    spec: dict


class UserPresetUpdateIn(BaseModel):
    name: str | None = None
    notes: str | None = None


@app.get("/api/user_presets")
def user_presets_list():
    return _load_user_presets()


@app.post("/api/user_presets")
def user_presets_add(body: UserPresetIn):
    try:
        spec = dsl.validate(body.spec)
    except dsl.DSLValidationError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    import datetime as _dt
    import uuid as _uuid
    items = _load_user_presets()
    entry = {
        "id": _uuid.uuid4().hex[:12],
        "name": body.name,
        "notes": body.notes,
        "spec": spec,
        "english": dsl.describe(spec),
        "created_ts": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    items.append(entry)
    _save_user_presets(items)
    return entry


@app.put("/api/user_presets/{item_id}")
def user_presets_update(item_id: str, body: UserPresetUpdateIn):
    items = _load_user_presets()
    for it in items:
        if it["id"] == item_id:
            if body.name is not None:
                it["name"] = body.name
            if body.notes is not None:
                it["notes"] = body.notes
            _save_user_presets(items)
            return it
    return JSONResponse({"error": "not found"}, status_code=404)


@app.delete("/api/user_presets/{item_id}")
def user_presets_remove(item_id: str):
    items = _load_user_presets()
    kept = [it for it in items if it["id"] != item_id]
    removed = len(kept) != len(items)
    _save_user_presets(kept)
    return {"removed": removed}


DEFAULT_PORT = 8601   # was 8501, which Streamlit apps also use by default


def _resolve_port(argv: list[str] | None = None) -> int:
    """--port N, else the SCREENER_PORT environment variable, else 8601."""
    import argparse
    ap = argparse.ArgumentParser(prog="python -m screener.webapp")
    ap.add_argument("--port", type=int,
                    default=int(_os.environ.get("SCREENER_PORT", DEFAULT_PORT)),
                    help=f"port to serve on (default {DEFAULT_PORT}, "
                         "or $SCREENER_PORT)")
    return ap.parse_args(argv).port




# API v2 (Phase 2): typed routes for the React dashboard, beside v1
from .api_v2 import router as _api_v2_router  # noqa: E402
app.include_router(_api_v2_router)

# The React dashboard (Phase 3), built from frontend/ into web/app/ by
# `npm run build`; served at /app beside the current UI.
from pathlib import Path as _Path  # noqa: E402
_APP_DIR = _Path(__file__).resolve().parent.parent / "web" / "app"
if _APP_DIR.exists():
    from fastapi.staticfiles import StaticFiles  # noqa: E402
    app.mount("/app", StaticFiles(directory=_APP_DIR, html=True), name="app")


# Keep this block LAST: everything above (v2 routes, the /app mount) must
# be registered before the server starts. Serve the imported module's app
# ("screener.webapp:app"), not this __main__ copy, so api_v2's
# `from . import webapp` sees the same app state instead of loading the
# panels a second time.
if __name__ == "__main__":
    import uvicorn
    storage.trim_log(config.DATA_DIR / "logs" / "webapp.log")
    port = _resolve_port()
    print(f"NSE screener dashboard: http://127.0.0.1:{port}/app/")
    # no per-request access log: it grew the service log by every page
    # view; errors and tracebacks are still logged
    uvicorn.run("screener.webapp:app", host="127.0.0.1", port=port, access_log=False)
