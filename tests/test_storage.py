"""Storage rules from the 2026-12-15 review: one datetime unit, atomic
writes, a cross-process lock for data writers."""
from __future__ import annotations

import json
import sys

import pandas as pd
import pytest

from screener import config, storage


def _frame(unit: str) -> pd.DataFrame:
    d = pd.to_datetime(["2024-01-01", "2024-01-02"]).as_unit(unit)
    return pd.DataFrame({"date": d, "x": [1.0, 2.0]})


class TestDates:
    def test_columns_and_index_become_ns(self):
        df = _frame("us").set_index(pd.DatetimeIndex(
            pd.to_datetime(["2024-02-01", "2024-02-02"]).as_unit("s")))
        df["ts"] = pd.to_datetime(["2024-01-01", "2024-01-02"]).as_unit(
            "ms").tz_localize("Asia/Kolkata")
        out = storage.normalize_dates(df)
        assert out["date"].dtype == "datetime64[ns]"
        assert out.index.dtype == "datetime64[ns]"
        assert out["ts"].dt.unit == "ns"

    def test_read_parquet_unifies_old_and_new_stores(self, tmp_path):
        """The 2026-12-15 crash: a pandas-2 store (ns) met pandas-3 data
        (us) in merge_asof. Through storage both sides read back as ns."""
        _frame("ns").to_parquet(tmp_path / "old.parquet")
        _frame("us").to_parquet(tmp_path / "new.parquet")
        a = storage.read_parquet(tmp_path / "old.parquet")
        b = storage.read_parquet(tmp_path / "new.parquet")
        assert a["date"].dtype == b["date"].dtype == "datetime64[ns]"
        m = pd.merge_asof(a.sort_values("date"), b.sort_values("date"),
                          on="date")
        assert len(m) == 2

    def test_writes_store_ns(self, tmp_path):
        p = tmp_path / "s.parquet"
        storage.write_parquet_atomic(_frame("us"), p)
        assert pd.read_parquet(p)["date"].dtype == "datetime64[ns]"


class TestAtomicWrites:
    def test_failed_parquet_write_keeps_the_old_file(self, tmp_path):
        p = tmp_path / "s.parquet"
        storage.write_parquet_atomic(_frame("ns"), p)
        bad = pd.DataFrame({"x": [object()]})          # pyarrow can't write this
        with pytest.raises(Exception):  # noqa: B017 — any writer error
            storage.write_parquet_atomic(bad, p)
        assert len(pd.read_parquet(p)) == 2
        assert [f.name for f in tmp_path.iterdir()] == ["s.parquet"]

    def test_text_json_jsonl(self, tmp_path):
        storage.write_text_atomic(tmp_path / "a.txt", "hi")
        storage.write_json_atomic(tmp_path / "b.json", {"k": 1})
        storage.write_jsonl_atomic(tmp_path / "c.jsonl", [{"a": 1}, '{"b": 2}'])
        storage.write_jsonl_atomic(tmp_path / "d.jsonl", [])
        assert (tmp_path / "a.txt").read_text() == "hi"
        assert json.loads((tmp_path / "b.json").read_text()) == {"k": 1}
        assert (tmp_path / "c.jsonl").read_text() == '{"a": 1}\n{"b": 2}\n'
        assert (tmp_path / "d.jsonl").read_text() == ""

    def test_csv(self, tmp_path):
        storage.write_csv_atomic(_frame("ns"), tmp_path / "u.csv", index=False)
        assert list(pd.read_csv(tmp_path / "u.csv").columns) == ["date", "x"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX advisory locks")
class TestFileLock:
    def test_second_holder_is_told_who_has_it(self, tmp_path):
        with storage.file_lock("job", lock_dir=tmp_path):
            with pytest.raises(storage.Busy, match="pid"):
                with storage.file_lock("job", lock_dir=tmp_path):
                    pass
        with storage.file_lock("job", lock_dir=tmp_path):   # released
            pass

    def test_cli_store_writers_refuse_while_an_update_runs(self, tmp_path,
                                                           monkeypatch):
        import argparse
        from screener import cli
        monkeypatch.setattr(config, "DATA_DIR", tmp_path)
        monkeypatch.setattr(cli, "_LOCK_WAIT", 0)
        ran = []

        def writer(a):
            ran.append(a)
        monkeypatch.setattr(cli, "_STORE_WRITERS", {writer})
        args = argparse.Namespace(func=writer)
        with storage.file_lock("data-update"):
            with pytest.raises(SystemExit, match="already running"):
                cli._dispatch(args)
        assert ran == []
        cli._dispatch(args)
        assert ran == [args]


class TestUserDataSafety:
    def test_corrupt_presets_are_set_aside_not_overwritten(self, tmp_path,
                                                           monkeypatch):
        from screener import webapp
        f = tmp_path / "user_presets.json"
        f.write_text("{not json")
        monkeypatch.setattr(webapp, "USER_PRESETS_FILE", f)
        assert webapp._load_user_presets() == []
        aside = list(tmp_path.glob("user_presets.corrupt-*.json"))
        assert len(aside) == 1 and aside[0].read_text() == "{not json"

    def test_backup_covers_the_pairs_log(self, tmp_path, monkeypatch):
        from screener import backup, webapp
        log = tmp_path / "pairs_screen_log.jsonl"
        log.write_text("{}\n")
        monkeypatch.setattr(webapp, "PAIRS_LOG_FILE", log)
        assert log in backup._evidence_files()


def test_parser_retry_shows_the_model_its_bad_answer(monkeypatch):
    import types
    from screener import parser
    calls = []

    class _Msgs:
        def __init__(self):
            self.replies = iter(["not json", json.dumps({
                "logic": "AND", "conditions": [{"type": "compare", "left": "close",
                                                "op": ">", "right": "ema_50"}]})])

        def create(self, **kw):
            calls.append(kw)
            return types.SimpleNamespace(content=[types.SimpleNamespace(
                type="text", text=next(self.replies))])

    client = types.SimpleNamespace(messages=_Msgs())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", lambda **k: client)
    parser.parse("close above 50 ema")
    retry = calls[1]["messages"]
    assert [m["role"] for m in retry] == ["user", "assistant", "user"]
    assert retry[1]["content"] == "not json"


def test_model_is_overridable_without_changing_the_config_hash(monkeypatch):
    before = config.config_hash()
    monkeypatch.setattr(config, "ANTHROPIC_MODEL", "claude-sonnet-5-5")
    assert "ANTHROPIC_MODEL" in config._OVERRIDABLE
    assert config.config_hash() == before


class TestStartupWarmUp:
    def test_warm_up_loads_state_when_a_store_exists(self, tmp_path, monkeypatch):
        from screener import webapp
        store = tmp_path / "prices.parquet"
        store.write_bytes(b"x")
        monkeypatch.setattr(config, "price_store", lambda uid=None: store)
        monkeypatch.setattr(config, "fno_list_file", lambda: tmp_path / "none.csv")
        monkeypatch.delenv("SCREENER_FORCE_DEMO", raising=False)
        calls = []
        monkeypatch.setattr(webapp, "_load_state",
                            lambda uid: calls.append(uid) or {"panels": {}})
        webapp._warm_up()
        # loads the active universe (later warm-up steps may ask for it again,
        # from the cache)
        assert calls and set(calls) == {webapp._ACTIVE_UNIVERSE}

    def test_warm_up_never_raises(self, tmp_path, monkeypatch, capsys):
        from screener import webapp
        store = tmp_path / "prices.parquet"
        store.write_bytes(b"x")
        monkeypatch.setattr(config, "price_store", lambda uid=None: store)

        def boom(uid):
            raise RuntimeError("bad store")
        monkeypatch.setattr(webapp, "_load_state", boom)
        webapp._warm_up()
        assert "warm-up failed: bad store" in capsys.readouterr().err
