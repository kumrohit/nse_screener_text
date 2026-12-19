"""Read the project's git-ignored .env into the environment (2026-12-19).

Background services (the bot, the web server under launchd) don't see the
variables you export in your shell, so secrets such as ANTHROPIC_API_KEY
and TELEGRAM_BOT_TOKEN can live in `.env` at the project root instead:
KEY=value lines, `#` comments allowed. A variable already set in the
environment always wins.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(path: Path | None = None) -> list[str]:
    """Set each KEY=value from .env that isn't already set; returns the
    names it set (never the values)."""
    p = path or ROOT / ".env"
    if not p.exists():
        return []
    done = []
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val
            done.append(key)
    return done
