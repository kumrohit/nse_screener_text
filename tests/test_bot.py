"""Telegram bot: client, linking, alerts, delivery rules, schedule, and
the commands end to end on the demo data, all against a fake Telegram."""
from __future__ import annotations

import datetime as dt
import itertools

import pytest

from screener import bot as bot_mod, config, notify, telegram_api, webapp


class FakeTelegram:
    def __init__(self):
        self.sent = []          # (kind, chat_id, text/caption, buttons)
        self.updates = []
        self.answered = []

    def send_text(self, chat_id, text, buttons=None, silent=False):
        self.sent.append(("text", chat_id, text, buttons))
        return {}

    def send_photo(self, chat_id, png, caption="", buttons=None, silent=False):
        self.sent.append(("photo", chat_id, caption, buttons, png))
        return {}

    def answer_callback(self, cid, text=""):
        self.answered.append(cid)

    def get_updates(self, offset, poll_seconds=50):
        out, self.updates = self.updates, []
        return out

    def set_commands(self, commands):
        pass

    def texts(self):
        return [s[2] for s in self.sent]


CHAT = 4242


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(notify, "ROOT", tmp_path)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    return tmp_path


@pytest.fixture
def linked(home):
    s = notify.load_settings()
    s["chats"] = [{"id": CHAT, "name": "me", "linked": "2026-12-18T10:00:00"}]
    notify.save_settings(s)
    return home


_UID = itertools.count(1)


def msg(text, chat=CHAT):
    return {"update_id": next(_UID), "message": {"chat": {"id": chat, "username": "u"}, "text": text}}


def drain(b):
    b.pool.submit(lambda: None).result(timeout=300)


# ------------------------------------------------------------------ client
def test_split_text_respects_limit_and_lines():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(300))
    parts = telegram_api.split_text(text, limit=1000)
    assert all(len(p) <= 1000 for p in parts)
    assert "\n".join(parts) == text
    assert telegram_api.split_text("short") == ["short"]
    assert all(len(p) <= 100 for p in telegram_api.split_text("y" * 450, limit=100))


def test_keyboard_rejects_long_callback_data():
    assert telegram_api.keyboard([("A", "chart:X")]) == {
        "inline_keyboard": [[{"text": "A", "callback_data": "chart:X"}]]}
    with pytest.raises(telegram_api.TelegramError):
        telegram_api.keyboard([("A", "x" * 65)])


def test_client_retries_after_429(monkeypatch):
    class Resp:
        def __init__(self, code, body):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    class Session:
        def __init__(self):
            self.calls = 0

        def post(self, url, data=None, files=None, timeout=None):
            self.calls += 1
            if self.calls == 1:
                return Resp(429, {"ok": False, "parameters": {"retry_after": 0}})
            return Resp(200, {"ok": True, "result": {"username": "screener_bot"}})

    monkeypatch.setattr(telegram_api.time, "sleep", lambda s: None)
    tg = telegram_api.Telegram("123:abc", session=Session())
    assert tg.get_me()["username"] == "screener_bot"
    assert tg.s.calls == 2
    with pytest.raises(telegram_api.TelegramError):
        telegram_api.Telegram("not-a-token")


# ------------------------------------------------------------------ token + linking
def test_token_from_env_then_dotenv(home, monkeypatch):
    assert notify.bot_token() is None
    notify.save_token("111:AAA")
    assert notify.bot_token() == "111:AAA"
    assert (home / ".env").stat().st_mode & 0o777 == 0o600
    notify.save_token("222:BBB")                       # replaced, not appended
    assert (home / ".env").read_text().count("TELEGRAM_BOT_TOKEN") == 1
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "333:CCC")
    assert notify.bot_token() == "333:CCC"


def test_link_code_is_one_time_and_expires(home, monkeypatch):
    code = notify.new_link_code()
    assert not notify.try_link(1, "x", "000000" if code != "000000" else "111111")
    assert notify.try_link(1, "x", code)
    assert notify.chat_ids(notify.load_settings()) == [1]
    assert not notify.try_link(2, "y", code)           # burned
    code = notify.new_link_code()
    later = notify.now_ist() + dt.timedelta(minutes=notify.LINK_CODE_MINUTES + 1)
    monkeypatch.setattr(notify, "now_ist", lambda: later)
    assert not notify.try_link(3, "z", code)


def test_unlinked_chats_are_ignored_and_start_links(home):
    tg = FakeTelegram()
    b = bot_mod.Bot(tg, pace=0)
    b.handle(msg("/today", chat=99))
    b.handle(msg("/today", chat=99))
    assert tg.sent == []                               # silent to strangers
    b.handle(msg("/start", chat=99))
    assert "private bot" in tg.texts()[-1]
    code = notify.new_link_code()
    b.handle(msg(f"/start {code}", chat=99))
    assert "Linked" in tg.texts()[-1]
    assert notify.chat_ids(notify.load_settings()) == [99]


# ------------------------------------------------------------------ evening (golden)
def _snap(**kw):
    base = {
        "as_of": "2026-12-18", "stale": False, "age_days": 0, "mode": "live",
        "benchmark": "NIFTY 500", "market": {"index_move": 0.42, "above_ema50": 57.0},
        "screens": [{"name": "Breakout + volume", "spec_hash": "abc123", "english": "...",
                     "matches": [
                         {"symbol": "TATAELXSI", "close": 7012.5, "ret_3m_pct": 18.2,
                          "pct_vs_ema50": 6.1, "industry": "IT"},
                         {"symbol": "M&M", "close": 3120.0, "ret_3m_pct": 9.9,
                          "pct_vs_ema50": 3.2, "industry": None}]}],
        "watch": [{"id": "w1", "symbol": "RELIANCE", "close": 1250.0, "stop": 1230.0,
                   "to_stop_pct": 1.6, "atr_pct": 2.0, "stop_hit": False, "still_holds": True,
                   "move_pct": 4.2, "tagged_date": "2026-11-20", "conditions": []},
                  {"id": "w2", "symbol": "JUMPY", "close": 90.0, "stop": 95.0,
                   "to_stop_pct": -5.3, "atr_pct": 4.0, "stop_hit": True, "still_holds": False,
                   "move_pct": -12.0, "tagged_date": "2026-11-02",
                   "conditions": [{"english": "close above EMA 50", "holds": False}]}],
        "pairs": [{"pair": "UNOMINDA/ASAHIINDIA", "short_leg": "UNOMINDA", "long_leg": "ASAHIINDIA",
                   "z_now": 2.31, "signal": True, "tradeable": True, "direction": "short UNOMINDA",
                   "half_life": 11.0, "hedge_ratio": 0.83, "oos_convergence": 0.6}],
        "pairs_fdr": 0,
        "movers": [{"symbol": "IDEA", "ret": 0.081, "abnormal": 0.072, "basis": "sector",
                    "linked": [{"title": "Board meeting: fund raising"}]}],
        "watch_events": [{"uid": "e1", "symbol": "RELIANCE", "title": "Acquisition",
                          "importance": "high", "detail": "Acquires 100% of XYZ",
                          "url": None, "value_cr": 250.0}],
        "upcoming": [{"date": "2026-12-22", "symbol": "RELIANCE", "title": "Board meeting"}],
        "sources_failing": [],
    }
    base.update(kw)
    return base


GOLDEN_DIGEST = """📊 <b>Evening digest · 2026-12-18</b>
NIFTY 500 +0.4% · 57% of members above their 50 EMA

<b>Screens</b>
• Breakout + volume: 2 matches (+1 new, −1 dropped) · top: TATAELXSI, M&amp;M

<b>Watchlist</b> (2)
Since tagged: RELIANCE +4.2%, JUMPY -12.0%
🛑 Stop hit: JUMPY
↘️ No longer meets its screen: JUMPY
⚠️ Within 1 ATR of stop: RELIANCE (1.6% away)

<b>Pairs</b>: 1 beyond ±2 in the top 100, 1 tradeable, 1 with out-of-sample reversion ≥ 50% · none pass false-discovery control
• UNOMINDA/ASAHIINDIA z +2.31

<b>Watchlist events</b>
• RELIANCE: Acquisition (₹250.00 cr)
• 2026-12-22 RELIANCE: Board meeting

<b>Stock-specific moves</b>
• IDEA +8.1% (+7.2% vs sector) · Board meeting: fund raising"""


def test_evening_digest_golden_and_alert_transitions():
    s = dict(notify.DEFAULTS)
    state = {"matches": {"abc123": ["TATAELXSI", "LT"]}, "pairs": []}
    text, alerts, new = notify.evening(_snap(), state, s)
    assert text == GOLDEN_DIGEST
    kinds = sorted(a.kind for a in alerts)
    assert kinds == ["event", "new_match", "pair", "watchlist", "watchlist", "watchlist"]
    nm = next(a for a in alerts if a.kind == "new_match")
    assert "M&amp;M" in nm.text and "TATAELXSI" not in nm.text.split("\n", 1)[1]
    stop = next(a for a in alerts if a.key.startswith("stop:"))
    assert "closed below your stop 95.00" in stop.text
    assert new["matches"]["abc123"] == ["TATAELXSI", "M&M"]
    # the same day again: nothing new to say
    _, again, _ = notify.evening(_snap(), new, s)
    assert again == []


def test_first_run_of_a_screen_sends_no_new_match_flood():
    text, alerts, _ = notify.evening(_snap(watch=[], pairs=[], watch_events=[]), {}, dict(notify.DEFAULTS))
    assert "(first run)" in text
    assert not [a for a in alerts if a.kind == "new_match"]


def test_privacy_hides_rupees():
    s = dict(notify.DEFAULTS, privacy=True)
    text, _, _ = notify.evening(_snap(), {}, s)
    assert "₹•••" in text and "250.00 cr" not in text


def test_pair_exit_when_spread_reverts():
    snap = _snap(pairs=[{"pair": "A/B", "short_leg": "A", "long_leg": "B", "z_now": 0.3,
                         "signal": False, "half_life": 5.0, "hedge_ratio": 1.0}])
    _, alerts, new = notify.evening(snap, {"pairs": ["A/B"]}, dict(notify.DEFAULTS))
    assert any(a.key.startswith("pair_exit:A/B") for a in alerts)
    assert new["pairs"] == []


def test_brief_orders_by_distance_to_stop(monkeypatch):
    monkeypatch.setattr(notify, "now_ist", lambda: dt.datetime(2026, 12, 22, 8, 45))
    text = notify.brief(_snap(), dict(notify.DEFAULTS))
    assert text.index("JUMPY") < text.index("RELIANCE")
    assert "within 1 ATR" in text
    assert "<b>Today on your names</b>" in text


# ------------------------------------------------------------------ delivery rules
def test_quiet_hours_wrap_midnight():
    s = dict(notify.DEFAULTS)
    assert notify.in_quiet(s, dt.datetime(2026, 12, 18, 23, 0))
    assert notify.in_quiet(s, dt.datetime(2026, 12, 18, 6, 59))
    assert not notify.in_quiet(s, dt.datetime(2026, 12, 18, 7, 0))
    assert not notify.in_quiet(dict(s, quiet=["13:00", "14:00"]), dt.datetime(2026, 12, 18, 23, 0))


def test_deliver_dedupes_mutes_and_queues(linked):
    tg = FakeTelegram()
    s = notify.load_settings()
    day = dt.datetime(2026, 12, 18, 19, 45)
    a = notify.Alert("watchlist", "stop:w1:2026-12-18", "stop!", symbol="RELIANCE")
    r = notify.deliver(tg, s, [a, a], day, pace=0)
    assert r["sent"] == 1 and r["duplicate"] == 1
    assert notify.deliver(tg, s, [a], day, pace=0)["duplicate"] == 1   # across runs too
    s["mutes"] = {"symbol:TCS": "2026-12-19T19:00"}
    b = notify.Alert("watchlist", "near:w9", "near", symbol="TCS")
    assert notify.deliver(tg, s, [b], day, pace=0)["muted"] == 1
    night = dt.datetime(2026, 12, 18, 23, 30)
    c = notify.Alert("event", "event:e5", "news", symbol="INFY")
    urgent = notify.Alert("system", "job_failed:x", "broke", urgent=True)
    r = notify.deliver(tg, s, [c, urgent], night, pace=0)
    assert r == {"sent": 1, "queued": 1, "muted": 0, "duplicate": 0, "failed": 0}
    assert notify.flush_queue(tg, s, night, pace=0) == {"sent": 0}
    assert notify.flush_queue(tg, s, dt.datetime(2026, 12, 19, 7, 5), pace=0)["sent"] == 1
    assert tg.texts() == ["stop!", "broke", "news"]
    assert notify.load_state()["queue"] == []


# ------------------------------------------------------------------ schedule
def test_due_jobs(linked):
    b = bot_mod.Bot(FakeTelegram(), pace=0)
    fri_evening = dt.datetime(2026, 12, 18, 19, 41)
    assert b.due(fri_evening) == ["evening"]
    assert b.due(dt.datetime(2026, 12, 18, 19, 30)) == []
    assert b.due(dt.datetime(2026, 12, 19, 20, 0)) == ["review"]    # Saturday: weekly review only
    assert b.due(dt.datetime(2026, 12, 21, 8, 46)) == ["brief"]   # Monday
    assert b.due(dt.datetime(2026, 12, 21, 16, 0)) == []          # brief too late now
    st = notify.load_state()
    st["digest_day"] = "2026-12-18"
    notify.save_state(st)
    assert b.due(fri_evening) == []


def test_parsers():
    assert bot_mod._sym(["nse:reliance"]) == "RELIANCE"
    assert bot_mod._sym(["M&M"]) == "M&M"
    assert bot_mod._sym(["<b>x</b>"]) is None
    assert bot_mod._float("5L") == 500000 and bot_mod._float("2cr") == 2e7
    assert bot_mod._float("1,50,000") == 150000 and bot_mod._float("abc") is None


# ------------------------------------------------------------------ commands on demo data
@pytest.fixture
def demo_bot(linked):
    webapp._state.clear()
    tg = FakeTelegram()
    b = bot_mod.Bot(tg, pace=0)
    yield b, tg
    b.pool.shutdown(wait=True)


def test_help_status_settings(demo_bot):
    b, tg = demo_bot
    b.handle(msg("/help"))
    assert "/chart" in tg.texts()[-1]
    b.handle(msg("/status"))
    assert "<b>Data</b>: demo" in tg.texts()[-1]
    b.handle(msg("/settings privacy on"))
    assert notify.load_settings()["privacy"] is True
    b.handle(msg("/settings quiet 23:00 06:30"))
    assert notify.load_settings()["quiet"] == ["23:00", "06:30"]
    b.handle(msg("/settings quiet 25:00"))
    assert "Try:" in tg.texts()[-1]
    b.handle(msg("/nonsense"))
    assert "Unknown command" in tg.texts()[-1]


def test_follow_run_why_and_digest(demo_bot):
    from screener import api_v2
    b, tg = demo_bot
    preset = api_v2.list_presets()[0]
    b.handle(msg(f"/follow {preset.id}"))
    assert notify.load_settings()["screens"][0]["spec_hash"] == preset.spec_hash
    b.handle(msg("/run 1"))
    drain(b)
    assert f"🔎 <b>{preset.name}</b>" in tg.texts()[-1]
    b.handle(msg("/why PULLBK 1"))
    drain(b)
    assert "conditions pass" in tg.texts()[-1]
    b.handle(msg("/today"))
    drain(b)
    assert "Evening digest" in tg.texts()[-1] and preset.name in tg.texts()[-1]
    b.handle(msg("/mute screen 1 2d"))
    assert f"screen:{preset.spec_hash}" in notify.load_settings()["mutes"]
    b.handle(msg("/unfollow 1"))
    assert notify.load_settings()["screens"] == []


def test_chart_watch_size_and_buttons(demo_bot):
    b, tg = demo_bot
    b.handle(msg("/chart pullbk"))
    drain(b)
    kind, chat, caption, buttons, png = tg.sent[-1]
    assert kind == "photo" and png[:4] == b"\x89PNG" and "PULLBK" in caption
    b.handle(msg("/watch PULLBK 1"))
    assert "Watching <b>PULLBK</b>" in tg.texts()[-1]
    b.handle(msg("/watch PULLBK"))
    assert "already" in tg.texts()[-1]
    b.handle(msg("/watchlist"))
    drain(b)
    assert "PULLBK" in tg.texts()[-1]
    b.handle(msg("/size PULLBK 5L"))
    drain(b)
    assert "📐" in tg.texts()[-1] or "No position" in tg.texts()[-1]
    b.handle(msg("/size PULLBK"))
    assert "How much capital" in tg.texts()[-1]
    # a button press from the linked chat runs the same handler
    b.handle({"update_id": 999, "callback_query": {
        "id": "q1", "data": "mute:symbol:PULLBK", "message": {"chat": {"id": CHAT}}}})
    assert "symbol:PULLBK" in notify.load_settings()["mutes"] and tg.answered == ["q1"]
    b.handle(msg("/unwatch PULLBK"))
    assert "Removed" in tg.texts()[-1]
    b.handle(msg("/chart NOSUCH"))
    drain(b)
    assert "No data" in tg.texts()[-1]


def test_evening_job_sends_digest_once_and_records_state(demo_bot, monkeypatch):
    b, tg = demo_bot
    s = notify.load_settings()
    s["run_update"] = False
    notify.save_settings(s)
    monkeypatch.setattr(notify, "now_ist", lambda: dt.datetime(2026, 12, 18, 19, 45))
    b.evening_job()
    digests = [t for t in tg.texts() if "Evening digest" in t]
    assert len(digests) == 1
    st = notify.load_state()
    assert st["digest_day"] == "2026-12-18" and st["digest_for"]
    b.evening_job()                                     # same data again: no repeat digest
    assert len([t for t in tg.texts() if "Evening digest" in t]) == 1


def test_failed_job_raises_a_system_alert(demo_bot):
    b, tg = demo_bot

    def broken_job():
        raise RuntimeError("disk full")
    b._guard(broken_job)
    assert "disk full" in tg.texts()[-1] and "broken" in tg.texts()[-1]


def test_pair_alerts_need_a_baseline_tradeability_and_oos_reversion():
    pairs = [
        {"pair": "A/B", "short_leg": "A", "long_leg": "B", "z_now": 2.5, "signal": True,
         "tradeable": True, "oos_convergence": 0.6, "half_life": 8.0, "hedge_ratio": 1.0},
        {"pair": "C/D", "short_leg": "C", "long_leg": "D", "z_now": -2.5, "signal": True,
         "tradeable": False, "oos_convergence": 0.9, "half_life": 8.0, "hedge_ratio": 1.0},
        {"pair": "E/F", "short_leg": "E", "long_leg": "F", "z_now": 3.0, "signal": True,
         "tradeable": True, "oos_convergence": 0.1, "half_life": 8.0, "hedge_ratio": 1.0}]
    snap = _snap(pairs=pairs, watch=[], watch_events=[])
    _, first, state = notify.evening(snap, {}, dict(notify.DEFAULTS))
    assert not [a for a in first if a.kind == "pair"]          # first run: baseline only
    _, alerts, _ = notify.evening(snap, {"pairs": []}, dict(notify.DEFAULTS))
    assert [a.key for a in alerts if a.kind == "pair"] == ["pair:A/B:2026-12-18"]
    loose = dict(notify.DEFAULTS, pair_min_oos=0.05)
    _, alerts, _ = notify.evening(snap, {"pairs": []}, loose)
    assert sorted(a.key for a in alerts if a.kind == "pair") == [
        "pair:A/B:2026-12-18", "pair:E/F:2026-12-18"]


def test_watched_symbol_without_data_is_named():
    w = {"id": "w3", "symbol": "JUMPY", "close": None, "stop": None, "to_stop_pct": None,
         "stop_hit": False, "still_holds": None, "move_pct": None, "tagged_date": "2026-12-04"}
    text, _, _ = notify.evening(_snap(watch=[w]), {}, dict(notify.DEFAULTS))
    assert "No price data (delisted, renamed or demo?): JUMPY" in text


def test_short_name():
    assert notify.short_name("Screening for: uptrend (close > EMA50)") == "Uptrend (close > EMA50)"
    assert len(notify.short_name("x" * 200)) == 60


def test_weekly_review_text_and_schedule(linked):
    card = {"name": "Breakout + volume", "n_forward": 7, "days_elapsed": 120, "eligible": True,
            "verdict": "retain", "promotion": True, "oos_mean_excess": 0.021, "oos_hit_rate": 0.58}
    weak = dict(card, name="Dip buy", promotion=False, verdict="retire", oos_mean_excess=-0.01, oos_hit_rate=0.4)
    young = dict(card, name="New one", eligible=False, verdict="insufficient_evidence", promotion=False,
                 n_forward=2, days_elapsed=30)
    text = notify.review([card, weak, young])
    assert "2 eligible for a verdict" in text
    assert "<b>Breakout + volume</b>: ⬆️ meets the promotion bar (20-bar excess +2.1%, hit 58%)" in text
    assert "<b>Dip buy</b>: ⚠️ RETIRE" in text and "New one: 2/6 cohorts, 30/90 days" in text
    assert "No tracked screens" in notify.review([])
    b = bot_mod.Bot(FakeTelegram(), pace=0)
    assert "review" in b.due(dt.datetime(2026, 12, 19, 10, 5))       # Saturday
    assert "review" not in b.due(dt.datetime(2026, 12, 19, 9, 55))
    assert "review" not in b.due(dt.datetime(2026, 12, 20, 10, 5))   # Sunday


def test_auto_track_fridays_once(demo_bot, monkeypatch):
    from screener import api_v2
    b, tg = demo_bot
    preset = api_v2.list_presets()[0]
    b.handle(msg(f"/follow {preset.id}"))
    s = notify.load_settings()
    snap = notify.snapshot(s)
    snap["screens"].append({"name": "empty", "spec_hash": "nope", "matches": []})
    fri = dt.datetime.fromisoformat(snap["as_of"] + "T19:45")
    made = []
    monkeypatch.setattr(api_v2, "cohort_create", lambda body: made.append(body) or None)
    monkeypatch.setattr(notify, "now_ist", lambda: fri)
    if fri.weekday() != 4:
        s["auto_track_weekday"] = fri.weekday()
    assert snap["screens"][0]["matches"]                     # the demo preset matches something
    got = b.auto_track(s, snap)
    assert len(got) == 1 and len(made) == 1
    assert made[0].name.startswith("weekly · ") and made[0].symbols
    assert "Tracking this week's matches" in tg.texts()[-1]
    assert b.auto_track(s, snap) == []                       # once per data day
    st = notify.load_state(); st.pop("tracked_for"); notify.save_state(st)
    assert b.auto_track(dict(s, auto_track=False), snap) == []
    assert b.auto_track(dict(s, auto_track_weekday=(fri.weekday() + 1) % 7), snap) == []
    assert b.auto_track(s, dict(snap, stale=True)) == []


def test_overnight_and_global_text():
    glob = {"fetched_at": "x", "error": None, "nifty": {"last": 1, "last_date": "2026-12-18", "day_pct": -0.4},
            "rows": [
                {"ticker": "^GSPC", "name": "S&P 500", "group": "United States", "last": 6000.0,
                 "last_date": "2026-12-18", "day_pct": 1.2, "corr": 0.41, "beta": 0.35,
                 "timing": "next Indian session", "is_level": False},
                {"ticker": "^VIX", "name": "VIX (US volatility)", "group": "United States", "last": 14.2,
                 "last_date": "2026-12-18", "day_pct": -5.0, "corr": -0.3, "beta": -0.02,
                 "timing": "next Indian session", "is_level": True},
                {"ticker": "^N225", "name": "Nikkei 225", "group": "Asia", "last": 40000.0,
                 "last_date": "2026-12-19", "day_pct": 0.5, "corr": 0.45, "beta": 0.3,
                 "timing": "same day", "is_level": False}]}
    lines = notify.overnight(glob)
    assert "S&amp;P 500 +1.2% · VIX (US volatility) 14.20 (-5.0%) · Nikkei 225 +0.5%" in lines
    assert any("S&amp;P 500 has the strongest" in x or "S&P 500 has the strongest" in x for x in lines)
    assert notify.overnight(None) == [] and notify.overnight({"rows": []}) == []
    text = notify.global_text(glob)
    assert "<b>United States</b>" in text and "<b>Asia</b>" in text
    assert "corr +0.41 next day" in text and "corr +0.45 same day" in text
    b = notify.brief(_snap(), dict(notify.DEFAULTS), glob)
    assert "<b>Overnight</b>" in b and b.index("Overnight") < b.index("RELIANCE")


def test_shortlist_lines():
    pk = {"as_of": "2026-12-18", "rank": "rel_volume", "considered": 40,
          "screens": [{"name": "a"}, {"name": "b"}],
          "picks": [{"symbol": "M&M", "close": 3100.0, "day_pct": 2.1, "vol_ratio": 3.4, "turnover_cr": 812.0,
                     "stop": 2990.0, "screens": ["Breakout", "Uptrend"]}]}
    lines = notify.shortlist(pk)
    assert "top 1 by relative volume from 2026-12-18's matches (40 names across 2 screens)" in lines[1]
    assert "<b>M&amp;M</b> 3,100.00 +2.1% · 3.4× vol · ₹812.00 cr · stop 2,990.00 · Breakout, Uptrend" in lines[2]
    assert "₹•••" in notify.shortlist(pk, privacy=True)[2]
    assert notify.shortlist(None) == [] and notify.shortlist({"picks": []}) == []
    b = notify.brief(_snap(), dict(notify.DEFAULTS), None, pk)
    assert "<b>Shortlist</b>" in b


def test_network_errors_never_carry_the_token():
    import requests

    class Boom:
        def post(self, url, **kw):
            raise requests.ConnectionError(f"Max retries exceeded with url: {url} (NameResolutionError)")
    tg = telegram_api.Telegram("8738:SECRETPART", session=Boom())
    with pytest.raises(telegram_api.TelegramError) as e:
        tg.get_updates(None, 1)
    assert "SECRETPART" not in str(e.value) and "<token>" in str(e.value)


def test_tradingview_urls_and_link_buttons():
    from screener import notify, telegram_api
    assert notify.tradingview_url("RELIANCE").endswith("symbol=NSE%3ARELIANCE")
    assert notify.tradingview_url("M&M").endswith("symbol=NSE%3AM_M")
    assert notify.tradingview_url("BAJAJ-AUTO").endswith("NSE%3ABAJAJ_AUTO")
    assert notify.tradingview_url("HDFCBANK", "ICICIBANK").endswith(
        "NSE%3AHDFCBANK%2FNSE%3AICICIBANK")
    kb = telegram_api.keyboard([[("a", "watch:X"), ("b", "https://x.test/" + "y" * 100)]])
    assert kb["inline_keyboard"][0][1] == {"text": "b", "url": "https://x.test/" + "y" * 100}
