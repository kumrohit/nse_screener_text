"""Notifications for the Telegram bot (2026-12-18).

Three layers, so the message logic is testable without Telegram or data:

1. `snapshot()` gathers today's facts through the same API v2 functions
   the dashboard uses (screens, watchlist, pairs, events, movers, data
   status) into one plain dict.
2. `evening()` / `brief()` are pure: snapshot + yesterday's state in,
   message texts, alerts and tomorrow's state out. Golden tests pin the
   wording.
3. `deliver()` applies the rules: dedupe key per alert, mutes, quiet
   hours (queued, sent when they end; system alerts exempt), the
   privacy switch (no rupee amounts, since text passes through
   Telegram's servers) and a gentle pace per chat.

Files (data/notify/, all written atomically): settings.json (linked
chats, alert screens, quiet hours, privacy, mutes, schedule), state.json
(what was true at the last digest, to detect what's new), sent.jsonl
(dedupe log, trimmed to 90 days). The bot token is never stored here:
it comes from TELEGRAM_BOT_TOKEN or the git-ignored .env at the project
root, so it isn't in backups either.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config, storage

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {
    "chats": [],                 # [{"id": int, "name": str, "linked": iso}]
    "screens": [],               # [{"name", "spec", "spec_hash"}]; empty = your top 3 most-run
    "quiet": ["22:00", "07:00"],  # IST; alerts wait until it ends (system alerts don't)
    "privacy": False,            # hide rupee amounts
    "mutes": {},                 # {"screen:<hash>" | "symbol:<SYM>": until iso}
    "digest_time": "19:40",      # weekdays, IST: update (if run_update) then digest
    "brief_time": "08:45",       # weekdays, IST
    "review_time": "10:00",      # Saturdays, IST: the weekly evidence review
    "run_update": True,
    "also_update": ["nse_etf", "nse_full"],   # after the digest, if backfilled
    "auto_track": True,          # Fridays: track each followed screen's matches as a cohort
    "auto_track_weekday": 4,     # 0 = Monday ... 4 = Friday
    "capital": None,             # default for /size
    "pair_min_oos": 0.5,         # alert only on pairs that reverted this often out of sample
    "alerts": {"new_match": True, "watchlist": True, "pairs": True,
               "events": True, "movers": True, "system": True},
}
LINK_CODE_MINUTES = 30
NEAR_STOP_ATR = 1.0


def _dir() -> Path:
    return config.DATA_DIR / "notify"


def settings_path():
    return _dir() / "settings.json"


def state_path():
    return _dir() / "state.json"


def sent_path():
    return _dir() / "sent.jsonl"


def now_ist() -> dt.datetime:
    return (dt.datetime.now(dt.timezone.utc)
            + dt.timedelta(hours=5, minutes=30)).replace(tzinfo=None)


# ------------------------------------------------------------------ settings / state
def load_settings() -> dict:
    p = settings_path()
    s = json.loads(p.read_text()) if p.exists() else {}
    out = json.loads(json.dumps(DEFAULTS))
    out.update({k: v for k, v in s.items() if k != "alerts"})
    out["alerts"].update(s.get("alerts", {}))
    return out


def save_settings(s: dict) -> None:
    storage.write_json_atomic(settings_path(), s, indent=1)


def load_state() -> dict:
    p = state_path()
    return json.loads(p.read_text()) if p.exists() else {}


def save_state(s: dict) -> None:
    storage.write_json_atomic(state_path(), s, indent=1)


def chat_ids(settings: dict) -> list[int]:
    return [int(c["id"]) for c in settings.get("chats", [])]


# ------------------------------------------------------------------ token + linking
def bot_token(file_first: bool = False) -> str | None:
    """TELEGRAM_BOT_TOKEN from the environment, else the project's
    git-ignored .env (KEY=value lines). `file_first`: read .env before
    the environment, for a running bot noticing `bot-setup --new-token`
    (its environment still holds the token it started with)."""
    tok = os.environ.get("TELEGRAM_BOT_TOKEN")
    if tok and not file_first:
        return tok.strip()
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.strip().startswith("TELEGRAM_BOT_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return tok.strip() if tok else None


def save_token(token: str) -> Path:
    """Write/replace TELEGRAM_BOT_TOKEN in .env, readable only by you."""
    env = ROOT / ".env"
    lines = [ln for ln in (env.read_text().splitlines() if env.exists() else [])
             if not ln.strip().startswith("TELEGRAM_BOT_TOKEN=")]
    lines.append(f"TELEGRAM_BOT_TOKEN={token.strip()}")
    storage.write_text_atomic(env, "\n".join(lines) + "\n")
    os.chmod(env, 0o600)
    return env


def new_link_code() -> str:
    s = load_settings()
    code = f"{secrets.randbelow(10**6):06d}"
    s["link"] = {"code": code, "until": (now_ist() + dt.timedelta(
        minutes=LINK_CODE_MINUTES)).isoformat(timespec="seconds")}
    save_settings(s)
    return code


def try_link(chat_id: int, name: str, code: str) -> bool:
    """One-time code from `bot-setup`: links this chat and burns the code."""
    s = load_settings()
    link = s.get("link") or {}
    if not code or code != link.get("code") or now_ist().isoformat() > link.get("until", ""):
        return False
    if int(chat_id) not in chat_ids(s):
        s["chats"].append({"id": int(chat_id), "name": name,
                           "linked": now_ist().isoformat(timespec="seconds")})
    s.pop("link", None)
    save_settings(s)
    return True


# ------------------------------------------------------------------ formatting
def esc(x) -> str:
    return html.escape(str(x), quote=False)


def pct(v, digits=1, signed=True) -> str:
    if v is None:
        return "—"
    return f"{v:+.{digits}f}%" if signed else f"{v:.{digits}f}%"


def money(v, privacy: bool, digits=0) -> str:
    if v is None:
        return "—"
    if privacy:
        return "₹•••"
    if abs(v) >= 1e7:
        return f"₹{v / 1e7:,.2f} cr"
    if abs(v) >= 1e5:
        return f"₹{v / 1e5:,.2f} L"
    return f"₹{v:,.{digits}f}"


def price(v) -> str:
    return "—" if v is None else f"{v:,.2f}"


@dataclass
class Alert:
    kind: str                     # new_match | watchlist | pair | event | movers | system
    key: str                      # dedupe key
    text: str                     # HTML
    buttons: list = field(default_factory=list)
    symbol: str | None = None
    screen: str | None = None     # spec hash
    urgent: bool = False          # ignores quiet hours (system)


def symbol_buttons(sym: str) -> list:
    row = [("📈 Chart", f"chart:{sym}"), ("👁 Watch", f"watch:{sym}"),
           ("📐 Size", f"size:{sym}"), ("🔕 Mute 1d", f"mute:symbol:{sym}")]
    return [row]


# ------------------------------------------------------------------ snapshot
def alert_screens(settings: dict) -> list[dict]:
    """Your chosen alert screens, else your three most-run screens."""
    if settings.get("screens"):
        return settings["screens"]
    from . import api_v2
    return [{"name": short_name(f.name), "spec": f.spec, "spec_hash": f.spec_hash}
            for f in api_v2.frequent(days=120, limit=3)]


def short_name(name: str, limit: int = 60) -> str:
    """A screen's display name: drop the English 'Screening for:' lead-in
    that unnamed screens carry, and cap the length."""
    n = name.removeprefix("Screening for:").strip()
    n = n[:1].upper() + n[1:]
    return n if len(n) <= limit else n[:limit - 1].rstrip() + "…"


def snapshot(settings: dict | None = None) -> dict:
    """Everything the digest and alerts need, as plain data."""
    from . import api_v2, trade_mgmt
    settings = settings or load_settings()
    st = api_v2._state()
    status = api_v2.status()
    snap = {"as_of": status.as_of, "stale": status.stale,
            "age_days": status.age_days, "mode": status.mode,
            "benchmark": status.benchmark_label, "screens": [], "watch": [],
            "pairs": [], "movers": [], "watch_events": [], "upcoming": [],
            "sources_failing": [], "market": {}}
    panels = st["panels"]
    # market: index move and the share of members above their 50 EMA
    bench = st.get("benchmark")
    if bench is not None and len(bench) > 1:
        snap["market"]["index_move"] = float(bench.iloc[-1] / bench.iloc[-2] - 1) * 100
    above = [bool(p["close"].iloc[-1] > p["ema_50"].iloc[-1]) for p in panels.values()
             if "ema_50" in p and len(p)]
    if above:
        snap["market"]["above_ema50"] = 100 * sum(above) / len(above)
    for scr in alert_screens(settings):
        try:
            res = api_v2.run(api_v2.RunIn(spec=scr["spec"]))
            snap["screens"].append({"name": scr["name"], "spec_hash": res.spec_hash,
                                    "english": res.english,
                                    "matches": [m.model_dump() for m in res.matches]})
        except Exception as exc:  # noqa: BLE001 — one bad screen never stops the digest
            snap["screens"].append({"name": scr["name"], "spec_hash": scr.get("spec_hash"),
                                    "error": str(exc)[:200], "matches": []})
    for w in api_v2.watchlist().items:
        d = w.model_dump()
        p = st.get("panels_all", panels).get(w.symbol)
        if p is not None and len(p) > 21:
            atr = trade_mgmt.wilder_atr(p, 20).iloc[-1]
            d["atr_pct"] = float(atr / p["close"].iloc[-1] * 100) if atr == atr else None
        snap["watch"].append(d)
    try:
        pr = api_v2.pairs_list(method="distance", entry_z=2.0, limit=100)
        snap["pairs"] = [p.model_dump() for p in pr.pairs]
        snap["pairs_fdr"] = pr.formation.n_q05
    except Exception:  # noqa: BLE001 — demo mode, no F&O list, ...
        pass
    try:
        snap["movers"] = [m.model_dump() for m in api_v2.movers(limit=5).movers]
    except Exception:  # noqa: BLE001
        pass
    syms = sorted({w["symbol"] for w in snap["watch"]})
    if syms:
        try:
            we = api_v2.watchlist_events(ahead=4, back=3)
            snap["upcoming"] = [e.model_dump() for e in we.upcoming]
            snap["watch_events"] = [e.model_dump() for e in we.recent
                                    if e.importance in ("high", "medium")]
        except Exception:  # noqa: BLE001
            pass
    snap["sources_failing"] = [s.name for s in api_v2._sources() if s.ok is False]
    return snap


# ------------------------------------------------------------------ evening
def evening(snap: dict, state: dict, settings: dict, late: bool = False
            ) -> tuple[str, list[Alert], dict]:
    """(digest text, alerts, new state). Pure."""
    priv = settings.get("privacy", False)
    on = settings.get("alerts", DEFAULTS["alerts"])
    day = snap["as_of"]
    new_state = {"matches": {}, "pairs": [], "watch": {}, "digest_for": day,
                 "events_seen": sorted(set(state.get("events_seen", []))
                                       | {e["uid"] for e in snap["watch_events"]})[-2000:]}
    alerts: list[Alert] = []
    lines = [f"📊 <b>Evening digest · {esc(day)}</b>" + (" <i>(late)</i>" if late else "")]
    m = snap.get("market", {})
    bits = []
    if "index_move" in m:
        bits.append(f"{esc(snap['benchmark'])} {pct(m['index_move'])}")
    if "above_ema50" in m:
        bits.append(f"{m['above_ema50']:.0f}% of members above their 50 EMA")
    if bits:
        lines.append(" · ".join(bits))
    if snap.get("stale"):
        lines.append(f"⚠️ Data is {snap.get('age_days')} day(s) old.")

    # screens: new / dropped names since the last digest
    lines.append("")
    lines.append("<b>Screens</b>")
    if not snap["screens"]:
        lines.append("• none yet: /follow a preset (see /screens)")
    for s in snap["screens"]:
        h = s.get("spec_hash") or s["name"]
        now_syms = [x["symbol"] for x in s["matches"]]
        before = state.get("matches", {}).get(h)
        new_state["matches"][h] = now_syms
        if s.get("error"):
            lines.append(f"• {esc(s['name'])}: couldn't run ({esc(s['error'][:80])})")
            continue
        new = [x for x in now_syms if before is not None and x not in before]
        dropped = [x for x in (before or []) if x not in now_syms]
        parts = ([f"+{len(new)} new"] if new else []) + ([f"−{len(dropped)} dropped"] if dropped else [])
        change = (" (first run)" if before is None
                  else f" ({', '.join(parts)})" if parts else " (no change)")
        top = ", ".join(esc(x) for x in now_syms[:3])
        n = len(now_syms)
        lines.append(f"• {esc(s['name'])}: {n} match{'' if n == 1 else 'es'}{change}"
                     + (f" · top: {top}" if top else ""))
        if new and on.get("new_match", True):
            rows = {x["symbol"]: x for x in s["matches"]}
            body = [f"🆕 <b>{esc(s['name'])}</b>: {len(new)} new match"
                    f"{'es' if len(new) > 1 else ''} on {esc(day)}"]
            for sym in new[:8]:
                r = rows[sym]
                body.append(f"• <b>{esc(sym)}</b> {price(r.get('close'))} · 3m "
                            f"{pct(r.get('ret_3m_pct'))} · vs 50 EMA {pct(r.get('pct_vs_ema50'))}"
                            + (f" · {esc(r['industry'])}" if r.get("industry") else ""))
            if len(new) > 8:
                body.append(f"…and {len(new) - 8} more")
            btns = [[(f"📈 {x}", f"chart:{x}") for x in new[:3]],
                    [(f"👁 Watch {new[0]}", f"watch:{new[0]}"), ("🔕 Mute screen 1d", f"mute:screen:{h}")]]
            alerts.append(Alert("new_match", f"new_match:{h}:{day}", "\n".join(body),
                                btns, screen=h))

    # watchlist
    if snap["watch"]:
        lines.append("")
        lines.append(f"<b>Watchlist</b> ({len(snap['watch'])})")
        hit = [w for w in snap["watch"] if w.get("stop_hit")]
        near = [w for w in snap["watch"] if not w.get("stop_hit")
                and w.get("to_stop_pct") is not None and w.get("atr_pct")
                and w["to_stop_pct"] <= NEAR_STOP_ATR * w["atr_pct"]]
        broke = [w for w in snap["watch"] if w.get("still_holds") is False]
        nodata = [w for w in snap["watch"] if w.get("close") is None
                  and w.get("universe_id", "nifty500") == "nifty500"]   # ETFs etc. aren't priced here
        best = sorted([w for w in snap["watch"] if w.get("move_pct") is not None],
                      key=lambda w: w["move_pct"], reverse=True)
        if best:
            lines.append("Since tagged: " + ", ".join(f"{esc(w['symbol'])} {pct(w['move_pct'])}"
                                             for w in best[:3]))
        if nodata:
            lines.append("No price data (delisted, renamed or demo?): "
                         + ", ".join(esc(w["symbol"]) for w in nodata) + " · /unwatch to remove")
        if hit:
            lines.append("🛑 Stop hit: " + ", ".join(esc(w["symbol"]) for w in hit))
        if broke:
            lines.append("↘️ No longer meets its screen: " + ", ".join(esc(w["symbol"]) for w in broke))
        if near:
            lines.append("⚠️ Within 1 ATR of stop: " + ", ".join(
                f"{esc(w['symbol'])} ({pct(w['to_stop_pct'], signed=False)} away)" for w in near))
        for w in snap["watch"]:
            flags = {"hit": bool(w.get("stop_hit")), "near": w in near,
                     "broken": w.get("still_holds") is False}
            new_state["watch"][w["id"]] = flags
            prev = state.get("watch", {}).get(w["id"], {})
            if not on.get("watchlist", True):
                continue
            if flags["hit"] and not prev.get("hit"):
                alerts.append(Alert("watchlist", f"stop:{w['id']}:{day}",
                    f"🛑 <b>{esc(w['symbol'])}</b> closed below your stop "
                    f"{price(w.get('stop'))} at {price(w.get('close'))} "
                    f"({pct(w.get('move_pct'))} since you tagged it on {esc(w['tagged_date'])}).",
                    symbol_buttons(w["symbol"]), symbol=w["symbol"]))
            elif flags["near"] and not prev.get("near") and not flags["hit"]:
                alerts.append(Alert("watchlist", f"near:{w['id']}:{day}",
                    f"⚠️ <b>{esc(w['symbol'])}</b> is {pct(w['to_stop_pct'], signed=False)} above "
                    f"its stop {price(w.get('stop'))}, less than one ATR "
                    f"({pct(w.get('atr_pct'), signed=False)}).",
                    symbol_buttons(w["symbol"]), symbol=w["symbol"]))
            if flags["broken"] and not prev.get("broken"):
                failed = [c["english"] for c in w.get("conditions", []) if c.get("holds") is False]
                alerts.append(Alert("watchlist", f"broken:{w['id']}:{day}",
                    f"↘️ <b>{esc(w['symbol'])}</b> no longer meets the screen you tagged it from"
                    + (f": {esc('; '.join(failed[:3]))}" if failed else "") + ".",
                    symbol_buttons(w["symbol"]), symbol=w["symbol"]))

    # pairs: newly beyond +/-2, and earlier signals that reverted
    if snap["pairs"] or state.get("pairs"):
        in_signal = {p["pair"]: p for p in snap["pairs"] if p.get("signal")}
        new_state["pairs"] = sorted(in_signal)
        first = "pairs" not in state                   # no baseline yet: no alert flood
        prev = set(state.get("pairs", []))
        min_oos = settings.get("pair_min_oos", DEFAULTS["pair_min_oos"])
        worth = {k: p for k, p in in_signal.items()
                 if p.get("tradeable") and (p.get("oos_convergence") or 0) >= min_oos}
        fresh = [] if first else [p for k, p in worth.items() if k not in prev]
        reverted = [p for p in snap["pairs"] if p["pair"] in prev and p.get("z_now") is not None
                    and abs(p["z_now"]) <= 0.5]
        lines.append("")
        tradeable = sum(1 for p in in_signal.values() if p.get("tradeable"))
        lines.append(f"<b>Pairs</b>: {len(in_signal)} beyond ±2 in the top 100, "
                     f"{tradeable} tradeable, {len(worth)} with out-of-sample reversion "
                     f"≥ {min_oos:.0%}" + ("" if snap.get("pairs_fdr") else
                                           " · none pass false-discovery control"))
        lines += [f"• {esc(k)} z {p['z_now']:+.2f}" for k, p in list(worth.items())[:5]]
        if on.get("pairs", True):
            for p in fresh[:5]:
                alerts.append(Alert("pair", f"pair:{p['pair']}:{day}",
                    f"↔️ <b>{esc(p['pair'])}</b> spread z {p['z_now']:+.2f} "
                    f"({esc(p.get('direction') or '')}). Half-life "
                    f"{p['half_life']:.0f} bars, hedge {p['hedge_ratio']:.2f}; "
                    f"out of sample it reverted {pct((p.get('oos_convergence') or 0) * 100, 0, False)} "
                    "of the time.",
                    [[("📈 Chart short", f"chart:{p['short_leg']}"),
                      ("📈 Chart long", f"chart:{p['long_leg']}")]]))
            for p in reverted[:5]:
                alerts.append(Alert("pair", f"pair_exit:{p['pair']}:{day}",
                    f"✅ <b>{esc(p['pair'])}</b> spread back to z {p['z_now']:+.2f}: "
                    "the exit level."))

    # filings on watched names since the last digest, and what's coming
    seen = set(state.get("events_seen", []))
    fresh_events = [e for e in snap["watch_events"] if e["uid"] not in seen]
    if fresh_events or snap["upcoming"]:
        lines.append("")
        lines.append("<b>Watchlist events</b>")
        for e in fresh_events[:6]:
            lines.append(f"• {esc(e['symbol'])}: {esc(e['title'])}"
                         + (f" ({money(e['value_cr'] * 1e7, priv)})" if e.get("value_cr") else ""))
        for e in snap["upcoming"][:4]:
            lines.append(f"• {esc(e['date'])} {esc(e['symbol'])}: {esc(e['title'])}")
        if on.get("events", True):
            for e in fresh_events:
                if e["importance"] == "high":
                    alerts.append(Alert("event", f"event:{e['uid']}",
                        f"📰 <b>{esc(e['symbol'])}</b>: {esc(e['title'])}"
                        + (f"\n{esc(e['detail'][:300])}" if e.get("detail") else "")
                        + (f"\n<a href=\"{esc(e['url'])}\">Filing</a>" if e.get("url") else ""),
                        symbol_buttons(e["symbol"]), symbol=e["symbol"]))

    if snap["movers"] and on.get("movers", True):
        lines.append("")
        lines.append("<b>Stock-specific moves</b>")
        for mv in snap["movers"][:5]:
            why = mv["linked"][0]["title"] if mv.get("linked") else "no filing"
            lines.append(f"• {esc(mv['symbol'])} {pct(mv['ret'] * 100)} "
                         f"({pct((mv.get('abnormal') or 0) * 100)} vs {esc(mv['basis'])}) · {esc(why)}")

    if snap["sources_failing"]:
        lines.append("")
        lines.append("⚠️ Not refreshed: " + ", ".join(esc(s) for s in snap["sources_failing"]))
    return "\n".join(lines), alerts, new_state


def overnight(glob: dict | None) -> list[str]:
    """Pre-market lines: what settled after Nifty's last close (the markets
    whose link is to the next Indian session) and Asia's latest. Pure."""
    if not glob or not glob.get("rows"):
        return []
    rows = glob["rows"]
    pick = ["^GSPC", "^IXIC", "^VIX", "^TNX", "BZ=F", "USDINR=X", "^N225", "^HSI"]
    by = {r["ticker"]: r for r in rows}
    bits = []
    for t in pick:
        r = by.get(t)
        if not r or r.get("day_pct") is None:
            continue
        val = (f"{r['last']:.2f}" if r.get("is_level") else pct(r["day_pct"]))
        bits.append(f"{esc(r['name'])} {val}" + (f" ({pct(r['day_pct'])})" if r.get("is_level") else ""))
    if not bits:
        return []
    strongest = max((r for r in rows if r.get("timing") == "next Indian session"
                     and r.get("corr") is not None and r.get("day_pct") is not None),
                    key=lambda r: abs(r["corr"]), default=None)
    out = ["", "<b>Overnight</b>", " · ".join(bits)]
    if strongest and strongest.get("beta") is not None:
        out.append(f"<i>{esc(strongest['name'])} has the strongest next-day link to Nifty "
                   f"(correlation {strongest['corr']:.2f}); on average Nifty moves "
                   f"{strongest['beta']:.2f}% per 1% there. Indicative, not a forecast.</i>")
    if glob.get("error"):
        out.append(f"<i>{esc(glob['error'][:120])}</i>")
    return out


def global_text(glob: dict) -> str:
    """/global: every market, grouped, with its link to Nifty. Pure."""
    lines = ["🌍 <b>Global markets</b>"]
    if glob.get("nifty", {}).get("day_pct") is not None:
        n = glob["nifty"]
        lines.append(f"Nifty 50 {pct(n['day_pct'])} on {esc(n['last_date'])}")
    group = None
    for r in glob["rows"]:
        if r["group"] != group:
            group = r["group"]
            lines += ["", f"<b>{esc(group)}</b>"]
        move = f"{r['last']:.2f} ({pct(r['day_pct'])})" if r.get("is_level") else pct(r["day_pct"])
        link = (f" · corr {r['corr']:+.2f} {'next day' if r['timing'] != 'same day' else 'same day'}"
                if r.get("corr") is not None else "")
        lines.append(f"• {esc(r['name'])} {move} · {esc(r['last_date'][5:])}{link}")
    lines += ["", "<i>corr = correlation of daily returns with Nifty 50 over the last year "
              "(US, Europe, commodities and FX against Nifty's next session). Indicative.</i>"]
    if glob.get("error"):
        lines.append(f"<i>{esc(glob['error'][:150])}</i>")
    return "\n".join(lines)


def shortlist(pk: dict | None, privacy: bool = False) -> list[str]:
    """Lines for the top-N volume shortlist (/api/v2/picks). Pure."""
    if not pk or not pk.get("picks"):
        return []
    how = "relative volume" if pk["rank"] == "rel_volume" else "value traded"
    out = ["", f"<b>Shortlist</b>: top {len(pk['picks'])} by {how} from {esc(pk['as_of'])}'s matches "
           f"({pk['considered']} names across {len(pk['screens'])} screens)"]
    for p in pk["picks"]:
        vol = f"{p['vol_ratio']:.1f}× vol" if p.get("vol_ratio") is not None else "vol —"
        to = money((p.get("turnover_cr") or 0) * 1e7, privacy)
        out.append(f"• <b>{esc(p['symbol'])}</b> {price(p.get('close'))} {pct(p.get('day_pct'))} · {vol} · {to}"
                   + (f" · stop {price(p['stop'])}" if p.get("stop") else "")
                   + f" · {esc(', '.join(p['screens'])[:60])}")
    out.append("<i>Volume marks interest, not direction; not backtested.</i>")
    return out


def brief(snap: dict, settings: dict, glob: dict | None = None, pk: dict | None = None) -> str:
    """Pre-market: overnight markets, watchlist stops, what's scheduled
    today on watched names."""
    today = now_ist().date().isoformat()
    lines = [f"🌅 <b>Pre-market · {esc(today)}</b> (data through {esc(snap['as_of'])})"]
    lines += overnight(glob)
    lines += shortlist(pk, settings.get("privacy", False))
    if (glob and glob.get("rows")) or (pk and pk.get("picks")):
        lines.append("")
    if not snap["watch"]:
        lines.append("Your watchlist is empty: /watch SYMBOL to add one.")
    else:
        for w in sorted(snap["watch"], key=lambda w: (w.get("to_stop_pct") is None,
                                                      w.get("to_stop_pct") or 0)):
            stop = (f"stop {price(w['stop'])} ({pct(w.get('to_stop_pct'), signed=False)} away"
                    + (", within 1 ATR" if w.get("atr_pct") and w.get("to_stop_pct") is not None
                       and w["to_stop_pct"] <= w["atr_pct"] else "") + ")"
                    if w.get("stop") else "no stop")
            lines.append(f"• <b>{esc(w['symbol'])}</b> {price(w.get('close'))} "
                         f"{pct(w.get('move_pct'))} · {stop}")
    todays = [e for e in snap["upcoming"] if e["date"] <= today]
    soon = [e for e in snap["upcoming"] if e["date"] > today]
    if todays:
        lines.append("")
        lines.append("<b>Today on your names</b>")
        lines += [f"• {esc(e['symbol'])}: {esc(e['title'])}" for e in todays]
    if soon:
        lines.append("")
        lines.append("<b>Coming up</b>")
        lines += [f"• {esc(e['date'])} {esc(e['symbol'])}: {esc(e['title'])}" for e in soon[:5]]
    return "\n".join(lines)


# ------------------------------------------------------------------ weekly review
def review(cards: list[dict]) -> str:
    """The weekly evidence review (EVIDENCE_PROTOCOL.md §4), from the
    /api/v2/scorecards rows. Pure."""
    if not cards:
        return ("🗂 <b>Weekly review</b>\nNo tracked screens yet. Track a screen's matches "
                "(dashboard, Screens → Track these matches) to start an out-of-sample record.")
    word = {"retain": "retain", "retire": "RETIRE", "watch": "watch",
            "insufficient_evidence": "not enough yet"}
    eligible = [c for c in cards if c["eligible"]]
    lines = [f"🗂 <b>Weekly review</b> · {len(cards)} tracked screens, {len(eligible)} eligible for a verdict"]
    for c in [c for c in cards if c["verdict"] == "retire" or c["promotion"]] + \
             [c for c in cards if c["verdict"] == "watch"]:
        tag = "⬆️ meets the promotion bar" if c["promotion"] else f"⚠️ {word[c['verdict']]}"
        lines.append(f"• <b>{esc(c['name'])}</b>: {tag} (20-bar excess {pct(_p(c['oos_mean_excess']))}, "
                     f"hit {pct(_p(c['oos_hit_rate']), 0, False)})")
    if eligible and not any(c["verdict"] in ("retire", "watch") or c["promotion"] for c in eligible):
        lines.append("Every eligible screen is holding up (retain).")
    closest = sorted([c for c in cards if not c["eligible"]], key=lambda c: -c["n_forward"])[:5]
    if closest:
        lines.append("")
        lines.append("<b>Closest to a verdict</b>")
        lines += [f"• {esc(c['name'])}: {c['n_forward']}/6 cohorts, {c['days_elapsed'] or 0}/90 days"
                  for c in closest]
    lines.append("")
    lines.append("Rules: EVIDENCE_PROTOCOL.md (signed 25 Jul). Weekly cohorts of one screen share "
                 "names, so they aren't independent: read early verdicts as indicative. "
                 "Note anything surprising in REVIEW_LOG.md.")
    return "\n".join(lines)


def _p(v):
    return None if v is None else 100 * v


# ------------------------------------------------------------------ delivery rules
def _hm(s: str) -> dt.time:
    h, m = s.split(":")
    return dt.time(int(h), int(m))


def in_quiet(settings: dict, when: dt.datetime) -> bool:
    start, end = (_hm(x) for x in settings.get("quiet", DEFAULTS["quiet"]))
    t = when.time()
    return (start <= t or t < end) if start > end else (start <= t < end)


def muted(settings: dict, alert: Alert, when: dt.datetime) -> bool:
    mutes = settings.get("mutes", {})
    for key in ([f"symbol:{alert.symbol}"] if alert.symbol else []) + \
               ([f"screen:{alert.screen}"] if alert.screen else []) + [f"kind:{alert.kind}"]:
        until = mutes.get(key)
        if until and until > when.isoformat():
            return True
    return False


def already_sent() -> set[str]:
    p = sent_path()
    if not p.exists():
        return set()
    keys = set()
    for line in p.read_text().splitlines():
        try:
            keys.add(json.loads(line)["key"])
        except (ValueError, KeyError):
            continue
    return keys


def _mark_sent(keys: list[str]) -> None:
    p = sent_path()
    cutoff = (now_ist() - dt.timedelta(days=90)).isoformat()
    rows = []
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("ts", "") >= cutoff:
                rows.append(r)
    ts = now_ist().isoformat(timespec="seconds")
    rows += [{"key": k, "ts": ts} for k in keys]
    storage.write_jsonl_atomic(p, rows)


def deliver(tg, settings: dict, alerts: list[Alert], when: dt.datetime | None = None,
            pace: float = 1.1) -> dict:
    """Send what's due; queue what falls in quiet hours. Returns counts."""
    when = when or now_ist()
    chats = chat_ids(settings)
    sent_keys = already_sent()
    state = load_state()
    queue = state.get("queue", [])
    report = {"sent": 0, "queued": 0, "muted": 0, "duplicate": 0, "failed": 0}
    done = []
    for a in alerts:
        if a.key in sent_keys or a.key in done:
            report["duplicate"] += 1
            continue
        if muted(settings, a, when):
            report["muted"] += 1
            continue
        if in_quiet(settings, when) and not a.urgent:
            if a.key not in {q["key"] for q in queue}:
                queue.append({"kind": a.kind, "key": a.key, "text": a.text,
                              "buttons": a.buttons, "symbol": a.symbol, "screen": a.screen})
            report["queued"] += 1
            continue
        ok = False
        for cid in chats:
            try:
                tg.send_text(cid, a.text, buttons=a.buttons or None)
                ok = True
            except Exception:  # noqa: BLE001 — one chat failing doesn't stop the rest
                report["failed"] += 1
            if pace:
                time.sleep(pace)
        if ok:
            done.append(a.key)
            report["sent"] += 1
    state = load_state()
    state["queue"] = queue
    save_state(state)
    if done:
        _mark_sent(done)
    return report


def flush_queue(tg, settings: dict, when: dt.datetime | None = None, pace: float = 1.1) -> dict:
    """Send what quiet hours held back, once they're over."""
    when = when or now_ist()
    state = load_state()
    queue = state.get("queue", [])
    if not queue or in_quiet(settings, when):
        return {"sent": 0}
    state["queue"] = []
    save_state(state)
    return deliver(tg, settings, [Alert(**q) for q in queue], when, pace)


def tradingview_url(symbol: str, other: str | None = None) -> str:
    """A TradingView chart for an NSE symbol, or the ratio of two
    (`other`) for a pair. TradingView writes '&' and '-' as '_'
    (M&M -> NSE:M_M, BAJAJ-AUTO -> NSE:BAJAJ_AUTO)."""
    from urllib.parse import quote

    def tv(s: str) -> str:
        return "NSE:" + s.upper().replace("&", "_").replace("-", "_")
    sym = tv(symbol) + (f"/{tv(other)}" if other else "")
    return "https://www.tradingview.com/chart/?symbol=" + quote(sym, safe="")
