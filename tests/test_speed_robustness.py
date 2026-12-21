"""21 Dec review: per-panel memo, cohort-list cache, log trimming, the
bot's token reload. Speed changes must not change any result."""
from __future__ import annotations

import pandas as pd

from screener import backtest, demo, evaluator, indicators, memo, notify, storage


def test_memo_identity_and_clear():
    panels, _, _ = demo.build_demo()
    p = panels["STEADY"]
    calls = []
    a = memo.get(p, "k", lambda: calls.append(1) or 41)
    b = memo.get(p, "k", lambda: calls.append(1) or 42)
    assert a == b == 41 and calls == [1]
    q = p.copy()                                   # equal data, different object
    assert memo.get(q, "k", lambda: 7) == 7
    memo.clear()
    assert memo.get(p, "k", lambda: 9) == 9


def test_weekly_panel_one_pass_matches_column_by_column():
    panels, _, _ = demo.build_demo()
    for p in panels.values():
        old = pd.DataFrame({
            "open": p["open"].resample("W-FRI").first(), "high": p["high"].resample("W-FRI").max(),
            "low": p["low"].resample("W-FRI").min(), "close": p["close"].resample("W-FRI").last(),
            "volume": p["volume"].resample("W-FRI").sum()}).dropna(subset=["close"])
        new = indicators.compute_weekly_panel(p)[old.columns]
        pd.testing.assert_frame_equal(old, new, check_dtype=False)


def test_memoised_backtest_equals_a_cold_one():
    panels, uni, bench = demo.build_demo()
    spec = {"logic": "AND", "conditions": [
        {"type": "trend", "direction": "up", "timeframe": "weekly"},
        {"type": "range", "field": "rsi", "max": 60}]}
    memo.clear()
    cold = backtest.backtest_spec(panels, uni, spec, benchmark=bench, sensitivity=True)
    warm = backtest.backtest_spec(panels, uni, spec, benchmark=bench, sensitivity=True)
    for k in ("n_events_total", "event_timeline"):
        assert cold[k] == warm[k]
    assert cold["horizons"] == warm["horizons"] and cold["sensitivity"] == warm["sensitivity"]
    # and the live evaluator agrees with itself across the memo
    memo.clear()
    first = evaluator.run_screen(panels, spec, uni)
    again = evaluator.run_screen(panels, spec, uni)
    pd.testing.assert_frame_equal(pd.DataFrame(first), pd.DataFrame(again))


def test_trim_log(tmp_path):
    p = tmp_path / "bot.log"
    p.write_bytes(b"".join(f"line {i}\n".encode() for i in range(100_000)))
    size = p.stat().st_size
    assert storage.trim_log(p, max_bytes=size - 1, keep_bytes=1000)
    kept = p.read_bytes()
    assert len(kept) <= 1000 and kept.endswith(b"line 99999\n") and kept.startswith(b"line ")
    assert (tmp_path / "bot.log.1").stat().st_size == size
    assert not storage.trim_log(p, max_bytes=10_000)          # small enough: untouched


def test_bot_picks_up_a_new_token_without_restart(tmp_path, monkeypatch):
    from screener import bot as bot_mod, telegram_api
    monkeypatch.setattr(notify, "ROOT", tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "111:OLD")
    (tmp_path / ".env").write_text("TELEGRAM_BOT_TOKEN=222:NEW\n")

    class Fake:
        def __init__(self, token, session=None, timeout=60):
            self._token = token

        def get_me(self):
            return {"username": "x"}
    b = bot_mod.Bot(Fake("111:OLD"), pace=0)
    monkeypatch.setattr(telegram_api, "Telegram", Fake)
    assert b.reload_token() and b.tg._token == "222:NEW"
    assert not b.reload_token()                                # nothing newer
    assert notify.bot_token() == "222:NEW"
