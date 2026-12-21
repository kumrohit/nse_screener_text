"""One place for how stores are read and written (2026-12-15 review).

Three rules every module follows by going through here:

1. Reads normalise datetimes to nanoseconds. pandas 3 parses and writes
   dates as datetime64[us]; stores written under pandas 2 hold
   datetime64[ns]. Most operations don't care, but some (merge_asof,
   which crashed `bhavcopy` mode on 2026-12-15) refuse mixed units, and
   a mix appears silently as soon as an old store meets fresh data.
   Writes normalise too, so every store converges on one unit.
2. Writes are atomic: write a temp file beside the target, then
   `os.replace` it in. A crash, a full disk or a killed process leaves
   the previous file intact instead of a truncated one. This matters
   most for the files that can't be re-fetched (cohorts, screen log,
   watchlist, presets).
3. Data updates take a cross-process lock, so an update started from
   the UI and one from the CLI or the daily schedule can't interleave
   their writes.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Iterator

import pandas as pd

DATE_UNIT = "ns"


# ------------------------------------------------------------------ dates
def _unit(dtype) -> str | None:
    """'ns'/'us'/... for numpy datetime64 and tz-aware dtypes, else None."""
    if not pd.api.types.is_datetime64_any_dtype(dtype):
        return None
    unit = getattr(dtype, "unit", None)          # DatetimeTZDtype
    if unit is None:
        import numpy as np
        unit = np.datetime_data(dtype)[0]
    return unit


def normalize_dates(df: pd.DataFrame) -> pd.DataFrame:
    """Every datetime column (tz-naive or tz-aware) and a DatetimeIndex
    converted to DATE_UNIT, in place of a copy only where needed."""
    if not isinstance(df, pd.DataFrame):
        return df
    for col in df.columns:
        unit = _unit(df[col].dtype)
        if unit is not None and unit != DATE_UNIT:
            df[col] = df[col].dt.as_unit(DATE_UNIT)
    if (isinstance(df.index, pd.DatetimeIndex)
            and df.index.unit != DATE_UNIT):
        df.index = df.index.as_unit(DATE_UNIT)
    return df


def read_parquet(path, **kw) -> pd.DataFrame:
    return normalize_dates(pd.read_parquet(path, **kw))


def read_csv(path, **kw) -> pd.DataFrame:
    return normalize_dates(pd.read_csv(path, **kw))


# ------------------------------------------------------------------ atomic writes
@contextlib.contextmanager
def _atomic_target(path) -> Iterator[Path]:
    """Yield a temp path beside `path`; on success, swap it in."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        yield tmp
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def write_parquet_atomic(df: pd.DataFrame, path, **kw) -> None:
    with _atomic_target(path) as tmp:
        normalize_dates(df.copy() if _has_other_units(df) else df) \
            .to_parquet(tmp, **kw)


def write_csv_atomic(df: pd.DataFrame, path, **kw) -> None:
    with _atomic_target(path) as tmp:
        df.to_csv(tmp, **kw)


def write_text_atomic(path, text: str) -> None:
    with _atomic_target(path) as tmp:
        with open(tmp, "w") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())


def write_json_atomic(path, obj, **kw) -> None:
    write_text_atomic(path, json.dumps(obj, **kw))


def write_jsonl_atomic(path, rows) -> None:
    """Rewrite a JSON-lines file (rotation, deletes, edits)."""
    lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
    write_text_atomic(path, "\n".join(lines) + ("\n" if lines else ""))


def _has_other_units(df: pd.DataFrame) -> bool:
    cols = any(_unit(t) not in (None, DATE_UNIT) for t in df.dtypes)
    idx = (isinstance(df.index, pd.DatetimeIndex)
           and df.index.unit != DATE_UNIT)
    return cols or idx


# ------------------------------------------------------------------ cross-process lock
class Busy(RuntimeError):
    """Another process holds the lock."""


def trim_log(path, max_bytes: int = 5_000_000, keep_bytes: int = 1_000_000) -> bool:
    """Keep a service log from growing without limit. launchd holds the
    log open in append mode, so it can't be rotated by renaming; instead,
    when it's over `max_bytes`, the previous contents go to `<name>.1`
    and the file is cut down to its last `keep_bytes`. Called at service
    start (every restart, and the bot's daily loop)."""
    from pathlib import Path
    p = Path(path)
    try:
        if not p.exists() or p.stat().st_size <= max_bytes:
            return False
        data = p.read_bytes()
        p.with_name(p.name + ".1").write_bytes(data)
        tail = data[-keep_bytes:]
        nl = tail.find(b"\n")
        tail = tail[nl + 1:] if nl >= 0 else tail
        with open(p, "r+b") as f:
            f.truncate(0)
            f.write(tail)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def file_lock(name: str, wait: float = 0.0, lock_dir=None) -> Iterator[None]:
    """Exclusive advisory lock on data/.locks/<name>.lock, held for the
    `with` block and released by the OS if the process dies. `wait`
    seconds to keep retrying before raising `Busy` (0 = fail at once).
    POSIX only (macOS/Linux); a no-op elsewhere."""
    try:
        import fcntl
    except ImportError:          # Windows: no advisory locks here
        yield
        return
    if lock_dir is None:
        from . import config
        lock_dir = config.DATA_DIR / ".locks"
    lock_dir = Path(lock_dir)
    lock_dir.mkdir(parents=True, exist_ok=True)
    path = lock_dir / f"{name}.lock"
    fh = open(path, "a+")
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    fh.seek(0)
                    holder = fh.read().strip() or "another process"
                    raise Busy(f"{name} is already running ({holder})") from None
                time.sleep(0.5)
        fh.seek(0)
        fh.truncate()
        fh.write(f"pid {os.getpid()} since "
                 f"{time.strftime('%Y-%m-%d %H:%M:%S')}")
        fh.flush()
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()
