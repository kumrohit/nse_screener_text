"""pyproject.toml and requirements.txt must list the same packages with
the same lower bounds (they drifted apart once: statsmodels, pdfplumber
and pydantic were missing from pyproject), and the lock must cover them."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _req(line: str) -> tuple[str, str] | None:
    line = line.split("#", 1)[0].strip()
    if not line or line.startswith("-"):
        return None
    m = re.match(r"([A-Za-z0-9_.\-]+)\s*(.*)", line)
    return m.group(1).lower(), m.group(2).replace(" ", "")


def test_pyproject_and_requirements_agree():
    py = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    declared = dict(filter(None, map(
        _req, py["dependencies"] + py["optional-dependencies"]["dev"])))
    listed = dict(filter(None, map(
        _req, (ROOT / "requirements.txt").read_text().splitlines())))
    assert declared == listed


def test_lock_pins_every_requirement():
    listed = {n for n, _ in filter(None, map(
        _req, (ROOT / "requirements.txt").read_text().splitlines()))}
    pinned = {m.group(1).lower() for m in re.finditer(
        r"^([A-Za-z0-9_.\-]+)==", (ROOT / "requirements.lock").read_text(), re.M)}
    assert listed <= pinned, listed - pinned
