"""Per-panel memo for results that depend only on one symbol's panel
(2026-12-21).

Measured on the real Nifty 500 store: every screen with a weekly
condition rebuilt 500 weekly panels on each run (7.3 s of a 7.5 s run);
a backtest recomputed forward returns and liquidity per symbol for the
main run and again for each of its 8 sensitivity variants (about 40% of
a 17 s backtest); support/resistance levels were recomputed for every
screen that used them. All of these are pure functions of one panel, so
they're computed once per panel object and reused until the data reloads.

Keyed by the panel's identity, holding a reference to it so a recycled
`id()` can never return another panel's results. `clear()` runs whenever
the server (re)loads a universe; the store is also bounded, oldest panel
first, so it can't grow without limit.

Callers must treat what they get back as read-only: the same object is
handed to every later caller.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any, Callable

import pandas as pd

MAX_PANELS = 8000          # NSE Full (~2,450) and Nifty 500 together, with room

_store: "OrderedDict[int, tuple[pd.DataFrame, dict]]" = OrderedDict()
_lock = threading.Lock()


def slot(panel: pd.DataFrame) -> dict:
    """The memo dict for this panel object (created on first use)."""
    key = id(panel)
    with _lock:
        hit = _store.get(key)
        if hit is not None and hit[0] is panel:
            return hit[1]
        d: dict = {}
        _store[key] = (panel, d)
        while len(_store) > MAX_PANELS:
            _store.popitem(last=False)
        return d


def get(panel: pd.DataFrame, key: Any, compute: Callable[[], Any]) -> Any:
    d = slot(panel)
    if key in d:
        return d[key]
    value = compute()
    d[key] = value
    return value


def clear() -> None:
    with _lock:
        _store.clear()


def size() -> int:
    return len(_store)
