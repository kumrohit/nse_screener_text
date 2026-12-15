"""Data versions (Phase 2, 2026-12-14).

A short id naming the exact data a result was computed from:
`<latest bar date>.<fingerprint>`, e.g. `2026-12-11.3f9a1c07`. The
fingerprint covers every input that changes a number on screen — the
price stores, corporate actions and their factors, symbol renames,
index membership, index closes, price repairs, the universe list — plus
the price source and benchmark settings. Two results with the same data
version saw the same data; `config_hash()` covers the tunables.

Files are fingerprinted by (size, modification time), not by hashing
their content: content hashing 50 MB of Parquet on every request would
cost seconds, and every writer here replaces files atomically, so a
rewrite always moves the mtime.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd

from . import config
from . import storage

_cache: dict = {}


def _inputs(universe_id: str) -> list[Path]:
    from . import repairs
    udir = config.universe_dir(universe_id)
    return [config.price_store(universe_id), config.BHAVCOPY_STORE,
            config.CORP_ACTIONS_STORE, config.IMPLIED_FACTORS_STORE,
            config.MANUAL_FACTORS_FILE, config.SYMBOL_CHANGES_FILE,
            config.INDEX_CLOSES_STORE, udir / "membership.parquet",
            repairs.repairs_file(universe_id),
            config.universe_file(universe_id)]


def _stamp(p: Path):
    try:
        st = p.stat()
        return [p.name, st.st_size, int(st.st_mtime)]
    except OSError:
        return [p.name, None, None]


def fingerprint(universe_id: str = config.DEFAULT_UNIVERSE) -> str:
    payload = {"files": [_stamp(p) for p in _inputs(universe_id)],
               "primary_source": config.PRIMARY_SOURCE,
               "benchmark_index": config.BENCHMARK_INDEX}
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()[:8]


def _latest_bar(universe_id: str) -> str | None:
    p = config.price_store(universe_id)
    if not p.exists():
        return None
    d = storage.read_parquet(p, columns=["date"])["date"].max()
    return None if pd.isna(d) else str(pd.Timestamp(d).date())


def current(universe_id: str = config.DEFAULT_UNIVERSE) -> dict:
    """{'id', 'as_of', 'fingerprint', 'primary_source', 'benchmark'}.
    Cached per fingerprint, so repeated calls cost a few stat()s."""
    fp = fingerprint(universe_id)
    key = (universe_id, fp)
    if key not in _cache:
        as_of = _latest_bar(universe_id)
        _cache.clear()
        _cache[key] = {"id": f"{as_of or 'none'}.{fp}", "as_of": as_of,
                       "fingerprint": fp,
                       "primary_source": config.PRIMARY_SOURCE,
                       "benchmark": config.BENCHMARK_INDEX}
    return dict(_cache[key])


def current_id(universe_id: str = config.DEFAULT_UNIVERSE) -> str:
    return current(universe_id)["id"]
