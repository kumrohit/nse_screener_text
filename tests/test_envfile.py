import os

from screener import envfile


def test_env_file_fills_only_missing(tmp_path, monkeypatch):
    p = tmp_path / ".env"
    p.write_text("# secrets\nANTHROPIC_API_KEY='sk-1'\nexport FOO_X=bar\nTELEGRAM_BOT_TOKEN=1:a\nbad line\n")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("FOO_X", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "keep")
    assert envfile.load(p) == ["ANTHROPIC_API_KEY", "FOO_X"]
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-1" and os.environ["FOO_X"] == "bar"
    assert os.environ["TELEGRAM_BOT_TOKEN"] == "keep"
    assert envfile.load(tmp_path / "missing") == []
