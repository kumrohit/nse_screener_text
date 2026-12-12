"""Price repairs — corrections for breaks in Yahoo's own history.

The price store keeps exactly what Yahoo returned. Yahoo's history has
faults that re-downloading reproduces (2026-12-12 review): adjustment
seams where the back-adjustment for a split/bonus stops at the wrong
date (GPIL, MOTILALOFS, CGCL break on 2024-01-01 though their actions
went ex in Jun/Oct 2024; TECHM halves on 26 Nov while NSE's own close
only dropped on 30 Nov), and one-day bad bars that double and snap back
(CONCORDBIO). Each confirmed fault is recorded here as a repair and
applied when indicator panels are built — never written into the price
store — so updates and refetches can't undo it, and removing a repair
reverts it.

Kinds:
  rescale  every bar BEFORE `before` is divided by `ratio` (volume is
           multiplied), putting old bars on the post-break basis
  drop     the listed dates are removed for that symbol
"""
from __future__ import annotations

import datetime as dt
import json
import uuid

import pandas as pd

from . import config
from .universes import DEFAULT_UNIVERSE

PRICE_COLS = ["open", "high", "low", "close"]


def repairs_file(universe_id: str = DEFAULT_UNIVERSE):
    return config.universe_dir(universe_id) / "price_repairs.json"


def load(universe_id: str = DEFAULT_UNIVERSE) -> list[dict]:
    path = repairs_file(universe_id)
    if not path.exists():
        return []
    return json.loads(path.read_text())


def _save(universe_id: str, repairs: list[dict]) -> None:
    path = repairs_file(universe_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(repairs, indent=1))
    tmp.replace(path)


def mtime(universe_id: str = DEFAULT_UNIVERSE) -> float | None:
    """Part of the indicator-cache key: adding or removing a repair
    must rebuild the panels."""
    path = repairs_file(universe_id)
    return path.stat().st_mtime if path.exists() else None


def add_rescale(symbol: str, before: str, ratio: float, note: str = "",
                universe_id: str = DEFAULT_UNIVERSE) -> dict:
    if not ratio or ratio <= 0:
        raise ValueError("ratio must be positive")
    before = str(pd.Timestamp(before).date())
    repairs = load(universe_id)
    if any(r["kind"] == "rescale" and r["symbol"] == symbol
           and r["before"] == before for r in repairs):
        raise ValueError(f"{symbol} already has a rescale before {before}")
    rec = {"id": uuid.uuid4().hex[:8], "kind": "rescale",
           "symbol": symbol, "before": before, "ratio": float(ratio),
           "note": note, "added": dt.date.today().isoformat()}
    repairs.append(rec)
    _save(universe_id, repairs)
    return rec


def add_drop(symbol: str, dates: list[str], note: str = "",
             universe_id: str = DEFAULT_UNIVERSE) -> dict:
    if not dates:
        raise ValueError("give at least one date to drop")
    rec = {"id": uuid.uuid4().hex[:8], "kind": "drop", "symbol": symbol,
           "dates": sorted(str(pd.Timestamp(d).date()) for d in dates),
           "note": note, "added": dt.date.today().isoformat()}
    repairs = load(universe_id)
    repairs.append(rec)
    _save(universe_id, repairs)
    return rec


def remove(repair_id: str, universe_id: str = DEFAULT_UNIVERSE) -> bool:
    repairs = load(universe_id)
    kept = [r for r in repairs if r["id"] != repair_id]
    if len(kept) == len(repairs):
        return False
    _save(universe_id, kept)
    return True


def apply(prices: pd.DataFrame, repairs: list[dict] | None = None,
          universe_id: str = DEFAULT_UNIVERSE) -> pd.DataFrame:
    """Long-format prices with every repair applied. Pure: returns a new
    frame, the input is untouched. Rescales stack in date order, so two
    seams on one symbol compound correctly."""
    repairs = load(universe_id) if repairs is None else repairs
    if not repairs or prices.empty:
        return prices
    out = prices.copy()
    for r in sorted(repairs, key=lambda r: r.get("before", "")):
        sym_mask = out["symbol"] == r["symbol"]
        if r["kind"] == "rescale":
            m = sym_mask & (out["date"] < pd.Timestamp(r["before"]))
            out.loc[m, PRICE_COLS] = out.loc[m, PRICE_COLS] / r["ratio"]
            if "volume" in out.columns:
                out.loc[m, "volume"] = out.loc[m, "volume"] * r["ratio"]
        elif r["kind"] == "drop":
            drop = pd.to_datetime(r["dates"])
            out = out.loc[~(sym_mask & out["date"].isin(drop))]
    return out.reset_index(drop=True)
