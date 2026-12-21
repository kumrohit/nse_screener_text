"""Telegram bot for the screener (2026-12-18).

    python -m screener.bot          run it (Ctrl-C to stop)

It does two things from one process:

* answers your commands (/today, /run, /chart, /watch, /size, ...) and
  button presses, from linked chats only; any other chat is ignored and
  logged once;
* runs its own schedule (weekdays, IST): the data update and the
  evening digest plus alerts at `digest_time`, the pre-market brief at
  `brief_time`, and whatever quiet hours held back once they end. If
  the computer was off at digest time, the digest goes out when the bot
  next starts, marked late (only for the latest data, never a backlog).

Read-mostly by design: it can add to your watchlist and change its own
settings, but it never places orders and holds no broker credentials.
Heavy work (screens, charts, the update) runs on one worker thread, so
the bot keeps answering /status while a screen runs.

Setup: `python -m screener.cli bot-setup` (see README, "Telegram bot").
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from . import notify
from .notify import esc, money, pct, price

log = logging.getLogger("screener.bot")

COMMANDS = [
    ("today", "evening digest for the latest data"),
    ("brief", "pre-market brief: watchlist stops and today's events"),
    ("screens", "your alert screens and the presets"),
    ("run", "run a screen: /run 2  or  /run <preset id>"),
    ("ask", "plain-English screen: /ask stocks breaking out on volume"),
    ("chart", "daily chart: /chart RELIANCE"),
    ("why", "why a stock matches a screen: /why RELIANCE 1"),
    ("watch", "add to watchlist: /watch RELIANCE [stop]"),
    ("unwatch", "remove from watchlist: /unwatch RELIANCE"),
    ("watchlist", "your watchlist with stops"),
    ("size", "position size: /size RELIANCE [capital]"),
    ("pairs", "pairs currently beyond ±2"),
    ("global", "global markets and their link to Nifty"),
    ("picks", "top 5 by volume from your screens' latest matches"),
    ("follow", "get alerts for a screen: /follow 3 or /follow <preset id>"),
    ("unfollow", "stop alerts for a screen: /unfollow 2"),
    ("mute", "mute alerts: /mute RELIANCE 3d · /mute screen 2 1w · /mute pairs 1d"),
    ("settings", "show settings; /settings privacy on, quiet 22:00 07:00, capital 500000"),
    ("review", "weekly evidence review: which screens hold up out of sample"),
    ("status", "data freshness and bot health"),
    ("update", "run the data update now"),
    ("help", "this list"),
]
DURATION = re.compile(r"^(\d+)([hdw])$")
SYMBOL = re.compile(r"^[A-Z0-9&\-]{1,20}$")


class Bot:
    def __init__(self, tg, pace: float = 1.1):
        self.tg = tg
        self.pace = pace
        self.offset = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bot-work")
        self.busy = threading.Lock()
        self.pending_ask: dict[str, dict] = {}   # token -> spec, for the Confirm button
        self.ignored: set[int] = set()
        self.started = notify.now_ist()
        self.last_error: str | None = None
        self.update_running = False

    # ------------------------------------------------------------ plumbing
    def settings(self) -> dict:
        return notify.load_settings()

    def reply(self, chat_id, text, buttons=None):
        try:
            self.tg.send_text(chat_id, text, buttons=buttons)
        except Exception as exc:  # noqa: BLE001
            log.warning("send failed: %s", exc)

    def heavy(self, chat_id, fn, *args):
        """Run `fn` on the worker; tell the user if they have to wait."""
        if self.busy.locked():
            self.reply(chat_id, "⏳ Working on the previous request; yours is next.")

        def job():
            with self.busy:
                try:
                    fn(chat_id, *args)
                except Exception as exc:  # noqa: BLE001
                    self.last_error = f"{type(exc).__name__}: {exc}"
                    log.error("command failed\n%s", traceback.format_exc())
                    self.reply(chat_id, f"⚠️ That failed: {esc(_detail(exc))}")
        return self.pool.submit(job)

    def poll_once(self, poll_seconds: int = 50) -> None:
        updates = self.tg.get_updates(self.offset, poll_seconds)
        for u in updates:
            self.offset = u["update_id"] + 1
            try:
                self.handle(u)
            except Exception:  # noqa: BLE001 — one bad update never kills the loop
                log.error("update failed\n%s", traceback.format_exc())

    # ------------------------------------------------------------ routing
    def handle(self, u: dict) -> None:
        if "callback_query" in u:
            return self.on_button(u["callback_query"])
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        cid, text = chat.get("id"), (msg.get("text") or "").strip()
        if cid is None or not text:
            return
        cmd, _, rest = text.partition(" ")
        cmd = cmd.split("@")[0].lstrip("/").lower()
        args = rest.split()
        allowed = notify.chat_ids(self.settings())
        if cmd == "start":
            return self.cmd_start(cid, chat, args)
        if cid not in allowed:
            if cid not in self.ignored:
                self.ignored.add(cid)
                log.warning("ignored chat %s (%s): not linked", cid, chat.get("username"))
            return
        if not text.startswith("/"):
            return self.reply(cid, "Commands start with /. Try /help.")
        fn = getattr(self, f"cmd_{cmd}", None)
        if fn is None:
            return self.reply(cid, f"Unknown command /{esc(cmd)}. Try /help.")
        return fn(cid, args, rest.strip())

    def on_button(self, q: dict) -> None:
        cid = (q.get("message") or {}).get("chat", {}).get("id")
        data = q.get("data") or ""
        if cid not in notify.chat_ids(self.settings()):
            return
        try:
            self.tg.answer_callback(q["id"])
        except Exception:  # noqa: BLE001
            pass
        kind, _, arg = data.partition(":")
        if kind == "chart":
            self.heavy(cid, self._chart, arg)
        elif kind == "watch":
            self.cmd_watch(cid, [arg], arg)
        elif kind == "size":
            self.cmd_size(cid, [arg], arg)
        elif kind == "mute":
            target = arg                              # symbol:XYZ | screen:<hash> | kind:pair
            self._set_mute(cid, target, "1d")
        elif kind == "askrun":
            spec = self.pending_ask.pop(arg, None)
            if spec is None:
                self.reply(cid, "That query expired; send /ask again.")
            else:
                self.heavy(cid, self._run_spec, spec, "Your query")
        elif kind == "run":
            self.cmd_run(cid, [arg], arg)

    # ------------------------------------------------------------ commands
    def cmd_start(self, cid, chat, args):
        name = chat.get("username") or chat.get("first_name") or str(cid)
        if cid in notify.chat_ids(self.settings()):
            return self.reply(cid, "Already linked. /help for commands.")
        if args and notify.try_link(cid, name, args[0]):
            self.reply(cid, "✅ Linked. You'll get the evening digest and alerts here.\n"
                            "/help lists the commands; /settings shows quiet hours and privacy.")
            log.info("linked chat %s (%s)", cid, name)
            return
        log.warning("refused /start from chat %s (%s)", cid, name)
        self.reply(cid, "This is a private bot. To link it, run "
                        "<code>python -m screener.cli bot-setup</code> on your computer "
                        "and send the /start code it prints.")

    def cmd_help(self, cid, args, rest):
        self.reply(cid, "<b>Commands</b>\n" + "\n".join(
            f"/{c} — {esc(d)}" for c, d in COMMANDS))

    def cmd_status(self, cid, args, rest):
        from . import api_v2
        st = api_v2.status()
        s = self.settings()
        state = notify.load_state()
        src = [x for x in api_v2._sources() if x.ok is False]
        lines = [f"<b>Data</b>: {esc(st.mode)} · through {esc(st.as_of)}"
                 + (f" · ⚠️ {st.age_days} days old" if st.stale else " · fresh"),
                 f"<b>Last digest</b>: {esc(state.get('digest_for') or 'none yet')}"
                 f" · queued alerts {len(state.get('queue', []))}",
                 f"<b>Schedule</b> (weekdays IST): update+digest {esc(s['digest_time'])}"
                 f"{'' if s['run_update'] else ' (digest only)'}, brief {esc(s['brief_time'])}",
                 f"<b>Bot</b>: up since {self.started:%d %b %H:%M}"
                 + (" · update running" if self.update_running else "")]
        if src:
            lines.append("⚠️ Event sources failing: " + ", ".join(esc(x.name) for x in src))
        if self.last_error:
            lines.append(f"Last error: {esc(self.last_error[:200])}")
        self.reply(cid, "\n".join(lines))

    def cmd_today(self, cid, args, rest):
        self.heavy(cid, self._today)

    def _today(self, cid):
        s = self.settings()
        snap = notify.snapshot(s)
        text, alerts, _ = notify.evening(snap, notify.load_state(), s)
        self.reply(cid, text, buttons=_screen_buttons(snap))

    def cmd_brief(self, cid, args, rest):
        self.heavy(cid, lambda c: self.reply(c, notify.brief(notify.snapshot(self.settings()),
                                                             self.settings(), self._global(),
                                                             self._picks())))

    def cmd_screens(self, cid, args, rest):
        from . import api_v2
        s = self.settings()
        mine = notify.alert_screens(s)
        lines = ["<b>Alert screens</b>" + ("" if s.get("screens") else " (your 3 most-run; /follow to choose)")]
        lines += [f"{i}. {esc(x['name'])}" for i, x in enumerate(mine, 1)] or ["none"]
        lines.append("")
        lines.append("<b>Presets</b> (/run &lt;id&gt;, /follow &lt;id&gt;)")
        lines += [f"• <code>{esc(p.id)}</code> {esc(p.name)}" for p in api_v2.list_presets()]
        self.reply(cid, "\n".join(lines))

    def _resolve_screen(self, token: str) -> dict | None:
        from . import api_v2
        mine = notify.alert_screens(self.settings())
        if token.isdigit() and 1 <= int(token) <= len(mine):
            return mine[int(token) - 1]
        for p in api_v2.list_presets():
            if token.lower() in (p.id.lower(), p.spec_hash):
                return {"name": p.name, "spec": p.spec, "spec_hash": p.spec_hash}
        for x in mine:
            if token == x.get("spec_hash"):
                return x
        return None

    def cmd_run(self, cid, args, rest):
        if not args:
            return self.reply(cid, "Which screen? /run 1 (see /screens) or /run &lt;preset id&gt;. "
                                   "For plain English use /ask.")
        scr = self._resolve_screen(args[0])
        if scr is None:
            return self.reply(cid, f"No screen {esc(args[0])}. See /screens.")
        self.heavy(cid, self._run_spec, scr["spec"], scr["name"])

    def _run_spec(self, cid, spec, name):
        from . import api_v2
        res = api_v2.run(api_v2.RunIn(spec=spec, log=True))
        lines = [f"🔎 <b>{esc(name)}</b> · {esc(res.as_of)}",
                 f"<i>{esc(res.english)}</i>",
                 f"{res.n_matches} of {res.universe_size} match"]
        for m in res.matches[:15]:
            lines.append(f"• <b>{esc(m.symbol)}</b> {price(m.close)} · 1m {pct(m.ret_1m_pct)}"
                         f" · 3m {pct(m.ret_3m_pct)} · RSI {m.rsi:.0f}" if m.rsi is not None else
                         f"• <b>{esc(m.symbol)}</b> {price(m.close)} · 3m {pct(m.ret_3m_pct)}")
        if res.n_matches > 15:
            lines.append(f"…and {res.n_matches - 15} more (dashboard shows all)")
        btns = [[(f"📈 {m.symbol}", f"chart:{m.symbol}") for m in res.matches[i:i + 3]]
                for i in range(0, min(6, len(res.matches)), 3)]
        self.reply(cid, "\n".join(lines), buttons=btns or None)

    def cmd_ask(self, cid, args, rest):
        if not rest:
            return self.reply(cid, "Describe the screen, e.g. /ask near 52-week high with rising volume")
        self.heavy(cid, self._ask, rest)

    def _ask(self, cid, text):
        import os
        import secrets as _s

        from . import dsl, parser
        if not os.environ.get("ANTHROPIC_API_KEY"):
            return self.reply(cid, "Plain-English screens need ANTHROPIC_API_KEY set where the bot runs.")
        spec, assumed = parser.parse_with_assumptions(text)
        spec = dsl.validate(spec)
        tok = _s.token_hex(4)
        if len(self.pending_ask) > 20:
            self.pending_ask.pop(next(iter(self.pending_ask)))
        self.pending_ask[tok] = spec
        lines = ["I read that as:", f"<i>{esc(dsl.describe(spec))}</i>"]
        if assumed:
            lines.append("Defaults I filled in: " + esc("; ".join(assumed)))
        self.reply(cid, "\n".join(lines), buttons=[[("▶️ Run it", f"askrun:{tok}")]])

    def cmd_chart(self, cid, args, rest):
        sym = _sym(args)
        if not sym:
            return self.reply(cid, "Usage: /chart RELIANCE")
        self.heavy(cid, self._chart, sym)

    def _chart(self, cid, sym):
        from . import api_v2, charts
        st = api_v2._state()
        panel = st.get("panels_all", st["panels"]).get(sym)
        if panel is None:
            return self.reply(cid, f"No data for {esc(sym)}.")
        stop = next((w["stop"] for w in api_v2._wl_read() if w["symbol"] == sym and w.get("stop")), None)
        try:
            ev = api_v2.symbol_events(sym, days=180, ahead=30)
            moves = [m.date for m in ev.moves]
            recent = [e for e in ev.recent if e.importance == "high"][:3]
            upcoming = ev.upcoming[:2]
        except Exception:  # noqa: BLE001
            moves, recent, upcoming = [], [], []
        png = charts.candle_png(panel, sym, stop=stop, move_dates=moves)
        last = panel.iloc[-1]
        cap = [f"<b>{esc(sym)}</b> {price(float(last['close']))} · {panel.index[-1]:%d %b %Y}"]
        if moves:
            cap.append("● = unusual stock-specific move")
        cap += [f"📰 {esc(e.date)} {esc(e.title)}" for e in recent]
        cap += [f"📅 {esc(e.date)} {esc(e.title)}" for e in upcoming]
        self.tg.send_photo(cid, png, "\n".join(cap),
                           buttons=[[("👁 Watch", f"watch:{sym}"), ("📐 Size", f"size:{sym}")],
                                    [("📈 TradingView", notify.tradingview_url(sym))]])

    def cmd_why(self, cid, args, rest):
        sym = _sym(args)
        if not sym or len(args) < 2:
            return self.reply(cid, "Usage: /why RELIANCE 1  (screen number from /screens, or a preset id)")
        scr = self._resolve_screen(args[1])
        if scr is None:
            return self.reply(cid, f"No screen {esc(args[1])}. See /screens.")
        self.heavy(cid, self._why, sym, scr)

    def _why(self, cid, sym, scr):
        from . import api_v2, dsl, evaluator, explain
        st = api_v2._state()
        panel = st.get("panels_all", st["panels"]).get(sym)
        if panel is None:
            return self.reply(cid, f"No data for {esc(sym)}.")
        spec = dsl.validate(scr["spec"])
        as_of = spec.get("as_of", "latest")
        sec, cap, cs, br = evaluator._cross_sectional_context(spec, st["panels"], st["universe"], as_of)
        ev = explain.explain_symbol(panel, spec, as_of, benchmark=st["benchmark"], symbol=sym,
                                    sector_by_symbol=sec, cap_tier_by_symbol=cap,
                                    cross_section=cs, breadth=br)
        n = sum(e["passed"] for e in ev)
        lines = [f"<b>{esc(sym)}</b> vs <b>{esc(scr['name'])}</b>: {n} of {len(ev)} conditions pass"]
        for e in ev:
            lines.append(f"{'✅' if e['passed'] else '❌'} {esc(e['description'])}\n    <i>{esc(e['evidence'])}</i>")
        self.reply(cid, "\n".join(lines))

    def cmd_watch(self, cid, args, rest):
        from . import api_v2
        sym = _sym(args)
        if not sym:
            return self.reply(cid, "Usage: /watch RELIANCE [stop]")
        stop = _float(args[1]) if len(args) > 1 else None
        if any(w["symbol"] == sym for w in api_v2._wl_read()):
            return self.reply(cid, f"{esc(sym)} is already on your watchlist.")
        try:
            item = api_v2.watchlist_add(api_v2.WatchAddIn(symbol=sym, stop=stop))
        except Exception as exc:  # noqa: BLE001
            return self.reply(cid, f"Couldn't add {esc(sym)}: {esc(_detail(exc))}")
        self.reply(cid, f"👁 Watching <b>{esc(item.symbol)}</b> from {price(item.close_at_tag)}"
                        + (f", stop {price(item.stop)}" if item.stop else
                           ". Add a stop with /watch again after /unwatch, or in the dashboard."))

    def cmd_unwatch(self, cid, args, rest):
        from . import api_v2
        sym = _sym(args)
        hits = [w for w in api_v2._wl_read() if w["symbol"] == sym]
        if not hits:
            return self.reply(cid, f"{esc(sym or '?')} isn't on your watchlist.")
        for w in hits:
            api_v2.watchlist_delete(w["id"])
        self.reply(cid, f"Removed {esc(sym)}.")

    def cmd_watchlist(self, cid, args, rest):
        self.heavy(cid, self._watchlist)

    def _watchlist(self, cid):
        from . import api_v2
        items = api_v2.watchlist().items
        if not items:
            return self.reply(cid, "Watchlist is empty. /watch SYMBOL [stop]")
        lines = [f"<b>Watchlist</b> ({len(items)})"]
        for w in sorted(items, key=lambda w: -(w.move_pct or -1e9)):
            flag = "🛑 " if w.stop_hit else ("↘️ " if w.still_holds is False else "")
            lines.append(f"{flag}<b>{esc(w.symbol)}</b> {price(w.close)} {pct(w.move_pct)}"
                         f" (vs index {pct(w.excess_pct)}) · {w.days_held}d"
                         + (f" · stop {price(w.stop)} ({pct(w.to_stop_pct, signed=False)})" if w.stop else ""))
        self.reply(cid, "\n".join(lines))

    def cmd_size(self, cid, args, rest):
        sym = _sym(args)
        if not sym:
            return self.reply(cid, "Usage: /size RELIANCE [capital]")
        capital = _float(args[1]) if len(args) > 1 else self.settings().get("capital")
        if not capital:
            return self.reply(cid, "How much capital? /size RELIANCE 500000, or set it once with "
                                   "/settings capital 500000")
        self.heavy(cid, self._size, sym, capital)

    def _size(self, cid, sym, capital):
        from . import api_v2
        priv = self.settings().get("privacy", False)
        out = api_v2.sizing(api_v2.SizingIn(symbols=[sym], capital=capital, max_position_pct=25.0,
                                            max_positions=1, heat_cap_pct=None))
        if not out.positions:
            why = out.excluded[0].reason if out.excluded else "no position"
            return self.reply(cid, f"No position for {esc(sym)}: {esc(why)}")
        p = out.positions[0]
        shares = "•••" if priv else f"{p.shares:,}"
        self.reply(cid, f"📐 <b>{esc(p.symbol)}</b> at {price(p.entry)}, risking 1% of "
                        f"{money(capital, priv)}\n"
                        f"• {shares} shares = {money(p.value, priv)} ({p.pct_of_capital:.1f}% of capital)\n"
                        f"• stop {price(p.stop_level)} ({pct((p.stop_level / p.entry - 1) * 100)}),"
                        f" risk {money(p.risk, priv)}"
                        + (f"\n• costs round trip {money(p.costs.total, priv)} ({p.costs.pct:.2f}%)"
                           if p.costs else "")
                        + f"\n<i>{esc(p.rationale)}</i>")

    def cmd_pairs(self, cid, args, rest):
        self.heavy(cid, self._pairs)

    def _pairs(self, cid):
        from . import api_v2
        out = api_v2.pairs_list(method="distance", entry_z=2.0, limit=100, signals_only=True)
        sig = [p for p in out.pairs if p.signal]
        if not sig:
            return self.reply(cid, "No pair in the top 100 is beyond ±2 today.")
        lines = [f"<b>Pairs beyond ±2</b> ({len(sig)})"
                 + ("" if out.formation.n_q05 else
                    "\n<i>None pass false-discovery control; treat as candidates, not signals.</i>")]
        for p in sig[:12]:
            lines.append(f"• <b>{esc(p.pair)}</b> z {p.z_now:+.2f} · {esc(p.direction or '')}"
                         f" · HL {p.half_life:.0f}d" + (" · F&amp;O" if p.tradeable else ""))
        self.reply(cid, "\n".join(lines))

    def cmd_picks(self, cid, args, rest):
        def go(c):
            pk = self._picks()
            lines = notify.shortlist(pk, self.settings().get("privacy", False))
            if not lines:
                return self.reply(c, "No shortlist: none of your screens matched a liquid stock on the latest day.")
            btns = [[(f"📈 {p['symbol']}", f"chart:{p['symbol']}") for p in pk["picks"][:3]],
                    [(f"📐 {p['symbol']}", f"size:{p['symbol']}") for p in pk["picks"][:3]]]
            self.reply(c, "\n".join(lines[1:]), buttons=btns)
        self.heavy(cid, go)

    def cmd_global(self, cid, args, rest):
        self.heavy(cid, self._global_cmd)

    def _global_cmd(self, cid):
        g = self._global()
        if not g:
            return self.reply(cid, "Couldn't reach Yahoo for global markets just now.")
        self.reply(cid, notify.global_text(g))

    def cmd_follow(self, cid, args, rest):
        if not args:
            return self.reply(cid, "Usage: /follow 2 or /follow &lt;preset id&gt; (see /screens)")
        scr = self._resolve_screen(args[0])
        if scr is None:
            return self.reply(cid, f"No screen {esc(args[0])}. See /screens.")
        s = self.settings()
        if not s.get("screens"):
            s["screens"] = notify.alert_screens(s)     # pin today's defaults first
        if not any(x.get("spec_hash") == scr.get("spec_hash") for x in s["screens"]):
            s["screens"].append({k: scr[k] for k in ("name", "spec", "spec_hash")})
        notify.save_settings(s)
        self.reply(cid, f"Following <b>{esc(scr['name'])}</b>. New matches arrive with the evening digest.")

    def cmd_unfollow(self, cid, args, rest):
        s = self.settings()
        if not s.get("screens"):
            s["screens"] = notify.alert_screens(s)
        n = int(args[0]) if args and args[0].isdigit() else 0
        if not 1 <= n <= len(s["screens"]):
            return self.reply(cid, "Usage: /unfollow 2 (number from /screens)")
        gone = s["screens"].pop(n - 1)
        notify.save_settings(s)
        self.reply(cid, f"Stopped alerts for {esc(gone['name'])}.")

    def cmd_mute(self, cid, args, rest):
        if not args:
            return self.reply(cid, "Usage: /mute RELIANCE 3d · /mute screen 2 1w · "
                                   "/mute pairs 1d · /mute RELIANCE off")
        dur = args[-1] if len(args) > 1 else "1d"
        if args[0].lower() == "screen" and len(args) >= 2:
            scr = self._resolve_screen(args[1])
            if scr is None:
                return self.reply(cid, "No such screen; see /screens.")
            target = f"screen:{scr['spec_hash']}"
            dur = args[2] if len(args) > 2 else "1d"
        elif args[0].lower() in ("pairs", "movers", "events", "watchlist", "new_match"):
            target = f"kind:{ {'pairs': 'pair', 'events': 'event'}.get(args[0].lower(), args[0].lower())}"
        else:
            sym = _sym(args)
            if not sym:
                return self.reply(cid, "Usage: /mute RELIANCE 3d")
            target = f"symbol:{sym}"
        self._set_mute(cid, target, dur)

    def _set_mute(self, cid, target, dur):
        s = self.settings()
        if dur == "off":
            s["mutes"].pop(target, None)
            notify.save_settings(s)
            return self.reply(cid, f"🔔 Unmuted {esc(target.split(':', 1)[1])}.")
        m = DURATION.match(dur)
        if not m:
            return self.reply(cid, "Duration like 6h, 3d or 2w (or off).")
        n, unit = int(m.group(1)), m.group(2)
        until = notify.now_ist() + dt.timedelta(**{{"h": "hours", "d": "days", "w": "weeks"}[unit]: n})
        s["mutes"] = {k: v for k, v in s["mutes"].items() if v > notify.now_ist().isoformat()}
        s["mutes"][target] = until.isoformat(timespec="minutes")
        notify.save_settings(s)
        self.reply(cid, f"🔕 Muted {esc(target.split(':', 1)[1][:20])} until {until:%d %b %H:%M} IST.")

    def cmd_settings(self, cid, args, rest):
        s = self.settings()
        if args:
            key = args[0].lower()
            try:
                if key == "privacy":
                    s["privacy"] = args[1].lower() in ("on", "yes", "true", "1")
                elif key == "quiet":
                    _hm(args[1]), _hm(args[2])
                    s["quiet"] = [args[1], args[2]]
                elif key in ("digest", "brief"):
                    _hm(args[1])
                    s[f"{key}_time"] = args[1]
                elif key == "pair_oos":
                    v = _float(args[1].rstrip("%"))
                    s["pair_min_oos"] = v / 100 if v > 1 else v
                elif key == "capital":
                    s["capital"] = _float(args[1])
                elif key == "update":
                    s["run_update"] = args[1].lower() in ("on", "yes", "true", "1")
                elif key == "autotrack":
                    s["auto_track"] = args[1].lower() in ("on", "yes", "true", "1")
                elif key in s["alerts"]:
                    s["alerts"][key] = args[1].lower() in ("on", "yes", "true", "1")
                else:
                    raise ValueError
            except (IndexError, ValueError):
                return self.reply(cid, "Try: /settings privacy on · quiet 22:00 07:00 · digest 19:40 · "
                                       "brief 08:45 · capital 500000 · update off · autotrack off · pairs off · pair_oos 50")
            notify.save_settings(s)
        live = {k: v for k, v in s["mutes"].items() if v > notify.now_ist().isoformat()}
        self.reply(cid, "\n".join([
            "<b>Settings</b>",
            f"Privacy (hide ₹ amounts): {'on' if s['privacy'] else 'off'}",
            f"Quiet hours: {s['quiet'][0]}–{s['quiet'][1]} IST (system alerts still come through)",
            f"Weekdays: {'update + ' if s['run_update'] else ''}digest {s['digest_time']}, brief {s['brief_time']}",
            f"Capital for /size: {money(s.get('capital'), s['privacy'])}",
            f"Pair alerts: tradeable, out-of-sample reversion ≥ {s['pair_min_oos']:.0%}",
            f"Weekly auto-tracking of followed screens (Fridays): {'on' if s.get('auto_track') else 'off'}",
            "Alerts: " + ", ".join(f"{k} {'on' if v else 'off'}" for k, v in s["alerts"].items()),
            "Mutes: " + (", ".join(f"{esc(k.split(':', 1)[1][:16])} to {v[5:16]}" for k, v in live.items())
                         or "none"),
            f"Linked chats: {len(s['chats'])}"]))

    def cmd_review(self, cid, args, rest):
        self.heavy(cid, lambda c: self.reply(c, self._review_text()))

    def _review_text(self) -> str:
        from . import api_v2
        return notify.review([c.model_dump() for c in api_v2.scorecards()])

    def review_job(self) -> None:
        s = self.settings()
        text = self._review_text()
        for c in notify.chat_ids(s):
            self.reply(c, text)

    def cmd_update(self, cid, args, rest):
        if self.update_running:
            return self.reply(cid, "An update is already running.")
        self.reply(cid, "🔄 Updating data; this usually takes a few minutes.")
        self.heavy(cid, lambda c: self.reply(c, self.run_update()))

    # ------------------------------------------------------------ jobs
    def run_update(self, universe: str = "nifty500") -> str:
        self.update_running = True
        try:
            r = subprocess.run([sys.executable, "-m", "screener.cli", "update", "--universe", universe],
                               cwd=notify.ROOT, capture_output=True, text=True, timeout=90 * 60)
            tail = (r.stdout + r.stderr).strip().splitlines()[-4:]
            if r.returncode == 0:
                if universe == "nifty500":
                    subprocess.run([sys.executable, "-m", "screener.cli", "backup"], cwd=notify.ROOT,
                                   capture_output=True, timeout=15 * 60)
                return "✅ " + esc(" ".join(tail)[:600])
            return f"⚠️ Update failed (exit {r.returncode}):\n<code>{esc(chr(10).join(tail)[:800])}</code>"
        except subprocess.TimeoutExpired:
            return "⚠️ Update timed out after 90 minutes."
        finally:
            self.update_running = False

    def evening_job(self, late: bool = False) -> None:
        from . import storage
        storage.trim_log(notify.ROOT / "data" / "logs" / "bot.log")
        s = self.settings()
        chats = notify.chat_ids(s)
        if s.get("run_update"):
            msg = self.run_update()
            if not msg.startswith("✅"):
                notify.deliver(self.tg, s, [notify.Alert(
                    "system", f"update_failed:{notify.now_ist():%Y-%m-%d}", msg, urgent=True)],
                    pace=self.pace)
        snap = notify.snapshot(s)
        state = notify.load_state()
        text, alerts, new_state = notify.evening(snap, state, s, late=late)
        if snap.get("stale"):
            alerts.append(notify.Alert("system", f"stale:{snap['as_of']}",
                                       f"⚠️ Data is {snap.get('age_days')} day(s) old (through "
                                       f"{esc(snap['as_of'])}). /update to retry.", urgent=True))
        if state.get("digest_for") != snap["as_of"]:
            for c in chats:
                try:
                    self.tg.send_text(c, text, buttons=_screen_buttons(snap),
                                      silent=notify.in_quiet(s, notify.now_ist()))
                except Exception as exc:  # noqa: BLE001
                    log.warning("digest send failed: %s", exc)
        notify.deliver(self.tg, s, alerts, pace=self.pace)
        cur = notify.load_state()                      # deliver() may have queued alerts
        cur.update(new_state)
        cur["digest_day"] = notify.now_ist().date().isoformat()
        notify.save_state(cur)
        self.auto_track(s, snap)
        self.update_other_universes(s)

    def auto_track(self, s: dict, snap: dict) -> list[str]:
        """Fridays: freeze each followed screen's matches as a forward
        cohort, so the screens you actually use build the 6 cohorts / 90
        days the evidence protocol needs (EVIDENCE_PROTOCOL.md §2) instead
        of a few cohorts spread over many screens. Once per data day; not
        on stale data; screens with no matches are skipped."""
        from . import api_v2
        now = notify.now_ist()
        if (not s.get("auto_track") or now.weekday() != s.get("auto_track_weekday", 4)
                or snap.get("stale") or snap["as_of"] != now.date().isoformat()):
            return []
        state = notify.load_state()
        if state.get("tracked_for") == snap["as_of"]:
            return []
        made = []
        for scr in snap["screens"]:
            syms = [m["symbol"] for m in scr.get("matches", [])][:200]
            spec = next((x["spec"] for x in notify.alert_screens(s)
                         if x.get("spec_hash") == scr.get("spec_hash")), None)
            if not syms or spec is None:
                continue
            try:
                api_v2.cohort_create(api_v2.CohortCreateIn(
                    spec=spec, symbols=syms, name=f"weekly · {scr['name'][:80]}"))
                made.append(f"{scr['name']} ({len(syms)})")
            except Exception as exc:  # noqa: BLE001 — never blocks the rest of the evening
                log.warning("auto-track %s failed: %s", scr["name"], exc)
        cur = notify.load_state()
        cur["tracked_for"] = snap["as_of"]
        notify.save_state(cur)
        if made:
            for c in notify.chat_ids(s):
                self.reply(c, "📌 Tracking this week's matches as forward cohorts (enter at Monday's "
                              "open): " + esc(", ".join(made)) + ". /review for where each stands.")
        return made

    def update_other_universes(self, s: dict) -> None:
        """After the digest, so it isn't delayed: refresh the other
        universes the dashboard can switch to (NSE ETFs, NSE Full), if
        they've been backfilled. A failure is a system alert."""
        from . import config
        if not s.get("run_update"):
            return
        for uid in s.get("also_update", []):
            if not config.price_store(uid).exists():
                continue
            msg = self.run_update(uid)
            log.info("update %s: %s", uid, msg[:200])
            if not msg.startswith("✅"):
                notify.deliver(self.tg, s, [notify.Alert(
                    "system", f"update_failed:{uid}:{notify.now_ist():%Y-%m-%d}",
                    f"⚠️ {esc(uid)}: {msg}", urgent=True)], pace=self.pace)

    def _global(self) -> dict | None:
        from . import global_markets
        try:
            return global_markets.snapshot(refresh=True)
        except Exception as exc:  # noqa: BLE001 — the brief goes out without it
            log.warning("global markets unavailable: %s", exc)
            return None

    def _picks(self) -> dict | None:
        from . import api_v2
        try:
            return api_v2.picks(n=5).model_dump()
        except Exception as exc:  # noqa: BLE001 — the brief goes out without it
            log.warning("shortlist unavailable: %s", exc)
            return None

    def brief_job(self) -> None:
        s = self.settings()
        text = notify.brief(notify.snapshot(s), s, self._global(), self._picks())
        for c in notify.chat_ids(s):
            self.reply(c, text)
        cur = notify.load_state()
        cur["brief_day"] = notify.now_ist().date().isoformat()
        notify.save_state(cur)

    def due(self, now: dt.datetime) -> list[str]:
        """Which scheduled jobs should run now (pure, for tests)."""
        s, state = self.settings(), notify.load_state()
        today = now.date().isoformat()
        jobs = []
        if now.weekday() < 5:
            if now.time() >= _hm(s["digest_time"]) and state.get("digest_day") != today:
                jobs.append("evening")
            # the brief only makes sense before the close
            if (_hm(s["brief_time"]) <= now.time() < dt.time(15, 30)
                    and state.get("brief_day") != today):
                jobs.append("brief")
        if (now.weekday() == 5 and now.time() >= _hm(s.get("review_time", "10:00"))
                and state.get("review_day") != today):
            jobs.append("review")
        if state.get("queue") and not notify.in_quiet(s, now):
            jobs.append("flush")
        return jobs

    def tick(self, now: dt.datetime | None = None) -> None:
        now = now or notify.now_ist()
        for job in self.due(now):
            if job == "evening":
                late = now.time() > (dt.datetime.combine(now.date(), _hm(self.settings()["digest_time"]))
                                     + dt.timedelta(hours=2)).time()
                self.pool.submit(self._guard, self.evening_job, late)
                self._mark_started("digest_day", now)
            elif job == "brief":
                self.pool.submit(self._guard, self.brief_job)
                self._mark_started("brief_day", now)
            elif job == "review":
                self.pool.submit(self._guard, self.review_job)
                self._mark_started("review_day", now)
            elif job == "flush":
                notify.flush_queue(self.tg, self.settings(), now, pace=self.pace)

    def _mark_started(self, key, now):
        # set immediately so the next tick doesn't queue the job twice;
        # the job sets it again when it finishes
        cur = notify.load_state()
        cur[key] = now.date().isoformat()
        notify.save_state(cur)

    def _guard(self, fn, *args):
        with self.busy:
            try:
                fn(*args)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.error("job failed\n%s", traceback.format_exc())
                s = self.settings()
                notify.deliver(self.tg, s, [notify.Alert(
                    "system", f"job_failed:{fn.__name__}:{notify.now_ist():%Y-%m-%d}",
                    f"⚠️ Scheduled {esc(fn.__name__.replace('_job', ''))} failed: "
                    f"{esc(_detail(exc))}", urgent=True)], pace=self.pace)

    def run_forever(self) -> None:
        try:
            self.tg.set_commands(COMMANDS)
        except Exception as exc:  # noqa: BLE001
            log.warning("setMyCommands failed: %s", exc)
        log.info("bot running; linked chats: %s", notify.chat_ids(self.settings()))
        backoff = 5
        rejected = False
        while True:
            try:
                self.tick()
                self.poll_once()
                backoff = 5
                rejected = False
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001 — network drops, Telegram hiccups
                if "Unauthorized" in str(exc) and self.reload_token():
                    continue
                if "Unauthorized" in str(exc):
                    if not rejected:
                        log.error("Telegram rejected the bot token (revoked or replaced?). "
                                  "Run `python3.12 -m screener.cli bot-setup --new-token`; the bot "
                                  "picks the new token up by itself within a few minutes.")
                    rejected = True
                    backoff = 120
                else:
                    log.warning("poll error: %s; retrying in %ss", exc, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 300)

    def reload_token(self) -> bool:
        """After a rejection: if .env now holds a different token (from
        `bot-setup --new-token`), switch to it without a restart."""
        from . import telegram_api
        fresh = notify.bot_token(file_first=True)
        current = getattr(self.tg, "_token", None)
        if not fresh or fresh == current:
            return False
        try:
            tg = telegram_api.Telegram(fresh)
            tg.get_me()
        except Exception:  # noqa: BLE001
            return False
        self.tg = tg
        import os
        os.environ["TELEGRAM_BOT_TOKEN"] = fresh
        log.info("switched to the new bot token from .env")
        return True


# ------------------------------------------------------------------ helpers
def _hm(s: str) -> dt.time:
    h, m = s.split(":")
    return dt.time(int(h), int(m))


def _sym(args) -> str | None:
    if not args:
        return None
    s = args[0].upper().removeprefix("NSE:").removesuffix(".NS")
    return s if SYMBOL.match(s) else None


def _float(x) -> float | None:
    try:
        x = str(x).lower().replace(",", "").replace("₹", "")
        mult = 1e5 if x.endswith(("l", "lakh")) else 1e7 if x.endswith(("cr", "crore")) else 1
        return float(x.rstrip("lakhcroe")) * mult
    except ValueError:
        return None


def _detail(exc) -> str:
    d = getattr(exc, "detail", None)
    if isinstance(d, list):
        return "; ".join(str(x) for x in d)[:300]
    return str(d or exc)[:300]


def _screen_buttons(snap) -> list | None:
    row = [(f"▶️ {s['name'][:18]}", f"run:{s['spec_hash']}") for s in snap.get("screens", [])
           if s.get("spec_hash")][:3]
    return [row] if row else None


def main(argv=None) -> None:
    from . import envfile, telegram_api
    envfile.load()                    # ANTHROPIC_API_KEY for /ask
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = notify.bot_token()
    if not token:
        sys.exit("No bot token. Run: python -m screener.cli bot-setup")
    if not notify.chat_ids(notify.load_settings()):
        log.warning("no chat linked yet: run `python -m screener.cli bot-setup` and send the "
                    "/start code to your bot")
    from . import storage
    storage.trim_log(notify.ROOT / "data" / "logs" / "bot.log")
    bot = Bot(telegram_api.Telegram(token))
    # one bot per machine: two would each send the digest and alerts.
    # A second copy (a terminal run while the service is up, say) waits
    # here as a standby and takes over if the first one stops.
    try:
        with storage.file_lock("telegram-bot", wait=0):
            _run(bot)
    except storage.Busy as busy:
        log.warning("%s: this copy waits as a standby and takes over if it stops "
                    "(Ctrl-C to quit)", busy)
        try:
            with storage.file_lock("telegram-bot", wait=10**9):
                log.info("the other copy stopped; this one takes over")
                _run(bot)
        except KeyboardInterrupt:
            log.info("stopped")


def _run(bot) -> None:
    try:
        bot.run_forever()
    except KeyboardInterrupt:
        log.info("stopped")


if __name__ == "__main__":
    main()
