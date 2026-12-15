"""Point-in-time Nifty 500 membership (Phase 1).

Screens and backtests on past dates must use the stocks that were in
the index ON THOSE DATES; using today's list for 2022 keeps only the
survivors (survivorship bias) and drops the stocks that fell out.

Source: NSE Indices' press releases (niftyindices.com/media), which
announce every change — the semi-annual reconstitutions (effective end
of March / end of September) and the interim replacements (mergers,
delistings, demergers, suspensions). Workflow:

  1. `fetch_press_list()`  — the media page -> every release's date,
     title and PDF link (saved under data/membership/).
  2. `download_releases()` — the PDFs of releases that can change Nifty
     500, since `start` (resumable; data/membership/pdf/).
  3. `parse_release()`     — Nifty 500 exclusions/inclusions + the
     effective date, from one PDF.
  4. `build_membership()`  — walk back from today's list, undoing each
     change, and check the index holds 500 stocks at every step.

Symbols are mapped to today's names (symbol_changes) so a stock renamed
after it left or joined is still matched.
"""
from __future__ import annotations

import datetime as dt
import html
import re
import time
from pathlib import Path

import pandas as pd
import requests

from . import config
from . import storage

MEDIA_URLS = ["https://www.niftyindices.com/media",
              "https://niftyindices.com/media"]
BASE = "https://www.niftyindices.com"
_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/124.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9"}

# releases that can change Nifty 500 membership...
_RELEVANT = re.compile(
    r"replacement|inclusion|exclusion|changes? in .*ind(?:ex|ices)|"
    r"reconstitut|semi.?annual|review of .*ind|nifty 500|broad.?based|"
    r"criteria", re.I)
# ...and families that never do
_IRRELEVANT = re.compile(
    r"fixed income|bharat bond|g-?sec|sdl|bond|debt|t-?bill|gilt|"
    r"nifty ipo|sme emerge|launch|licen[cs]|webinar|award|newsletter|"
    r"methodology consultation|market consultation", re.I)


def membership_dir() -> Path:
    d = config.DATA_DIR / "membership"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------ 1. list
_A_RE = re.compile(
    r'<a[^>]+href="(?P<href>[^"]*Press_Release/(?P<file>ind_prs(?P<d>\d{8})'
    r'(?:_\d+)?\.pdf))"[^>]*>(?P<text>.*?)</a>', re.I | re.S)


def parse_press_list(page: str) -> pd.DataFrame:
    """Every press-release link on the media page: date (from the file
    name, ind_prsDDMMYYYY[_n].pdf), title (link text), url, file."""
    rows = []
    for m in _A_RE.finditer(page):
        title = html.unescape(re.sub(r"<[^>]+>", " ", m.group("text")))
        title = re.sub(r"\s+", " ", title).strip()
        try:
            date = dt.datetime.strptime(m.group("d"), "%d%m%Y").date()
        except ValueError:
            continue
        href = m.group("href")
        url = href if href.startswith("http") else BASE + "/" + href.lstrip("/")
        rows.append({"date": date, "title": title, "url": url,
                     "file": m.group("file")})
    df = pd.DataFrame(rows, columns=["date", "title", "url", "file"])
    if df.empty:
        return df
    # one row per file; keep the longest title seen for it
    df["tlen"] = df["title"].str.len()
    df = (df.sort_values("tlen").drop_duplicates("file", keep="last")
          .drop(columns="tlen").sort_values(["date", "file"]))
    return df.reset_index(drop=True)


def fetch_press_list() -> pd.DataFrame:
    """Download the media page (saved as data/membership/media.html)."""
    last_exc = None
    for url in MEDIA_URLS:
        try:
            r = requests.get(url, headers=_HEADERS, timeout=60)
            r.raise_for_status()
            df = parse_press_list(r.text)
            if df.empty:
                raise ValueError("no press-release links found on the page")
            (membership_dir() / "media.html").write_text(r.text)
            storage.write_csv_atomic(df, membership_dir() / "press_releases.csv",
                                     index=False)
            return df
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    raise RuntimeError(f"couldn't read the NSE Indices media page: {last_exc}")


def relevant(df: pd.DataFrame, start: dt.date) -> pd.DataFrame:
    title = df["title"].fillna("")
    keep = (pd.to_datetime(df["date"]).dt.date >= start) \
        & title.str.contains(_RELEVANT) & ~title.str.contains(_IRRELEVANT)
    return df[keep].reset_index(drop=True)


# ------------------------------------------------------- 2. download
def _looks_like_pdf(content: bytes) -> bool:
    return content[:5] == b"%PDF-"


def download_releases(releases: pd.DataFrame, pause: float = 1.0,
                      progress=print) -> dict:
    """Fetch each release's PDF into data/membership/pdf/ unless it is
    already there. Returns {'downloaded', 'had', 'failed': [...]}."""
    pdf_dir = membership_dir() / "pdf"
    pdf_dir.mkdir(exist_ok=True)
    rep = {"downloaded": 0, "had": 0, "failed": []}
    s = requests.Session()
    s.headers.update(_HEADERS)
    for i, row in enumerate(releases.itertuples(index=False), 1):
        dest = pdf_dir / row.file
        if dest.exists() and _looks_like_pdf(dest.read_bytes()[:8]):
            rep["had"] += 1
            continue
        ok = False
        for url in (row.url, row.url.replace("://www.", "://"),
                    f"{BASE}/Press_Release/{row.file}"):
            try:
                r = s.get(url, timeout=60)
                if r.ok and _looks_like_pdf(r.content):
                    tmp = dest.with_suffix(".tmp")
                    tmp.write_bytes(r.content)
                    tmp.replace(dest)
                    ok = True
                    break
            except Exception:  # noqa: BLE001
                pass
        if ok:
            rep["downloaded"] += 1
        else:
            rep["failed"].append(row.file)
        if i % 20 == 0:
            progress(f"[membership] {i}/{len(releases)} releases checked")
        time.sleep(pause)
    return rep


# ------------------------------------------------------------ 3. parse
_MONTHS = ("January|February|March|April|May|June|July|August|September|"
           "October|November|December")
_DATE_RE = re.compile(
    rf"(?:effective|w\.e\.f\.?|with effect)\s*(?:from\s*)?({_MONTHS})\s+"
    rf"(\d{{1,2}}),?\s*(\d{{4}})", re.I)
_HEAD_RE = re.compile(r"^\s*(?:\(?[0-9]{1,2}[).]|\(?[a-z][).]|[A-Z]\.)\s+(.+?)\s*$")
_ROW_RE = re.compile(
    r"^\s*(\d{1,3})\s+(?:(.+?)\s+)?([A-Z0-9][A-Z0-9&\-_.]*)\s*\*?\s*$")
_MODE_RE = re.compile(
    r"following compan(?:y|ies) (?:is|are) being (excluded|included)", re.I)
_SPINOFF_RE = re.compile(r"has decided to exclude")


def _is_n500(name: str) -> bool:
    n = re.sub(r"[^a-z0-9 ]", "", str(name).lower()).strip()
    return n in ("nifty 500", "nifty500")


def _date(m) -> dt.date:
    return dt.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}",
                                "%B %d %Y").date()


def text_of(pdf_path: Path) -> str:
    """PDF text, cached next to the PDFs (extraction is slow)."""
    cache = membership_dir() / "text" / (pdf_path.stem + ".txt")
    if cache.exists():
        return cache.read_text()
    import pdfplumber
    with pdfplumber.open(pdf_path) as pdf:
        t = "\n".join(p.extract_text() or "" for p in pdf.pages)
    cache.parent.mkdir(exist_ok=True)
    storage.write_text_atomic(cache, t)
    return t


def parse_text(t: str) -> list[dict]:
    """Nifty 500 changes in a release's text: [{date, symbol, action}]
    with action 'in' / 'out'. Sections look like

        3) NIFTY 500
        The following companies are being excluded:
        Sr. No. Company Name Symbol
        1 Alembic Ltd. ALEMBICLTD
        ...
        The following companies are being included:

    A long name can wrap so the number and symbol sit alone on a line
    ("16 JCHAC"). The effective date is the last "effective from / w.e.f.
    <date>" before the section (it often wraps across lines).

    Notices excluding a temporary spin-off listing (JIOFIN 2023, TMCV
    2025, ...) are skipped: NSE adds the dummy automatically on the
    parent's ex-date and drops it within weeks, so modelling neither
    keeps the index at exactly 500 — a sharper consistency check."""
    events: list[dict] = []
    if _SPINOFF_RE.search(t) and re.search(r"Sr\. No\. Index Name", t):
        return events
    lines = t.splitlines()
    dates = [(m.start(), _date(m)) for m in _DATE_RE.finditer(t)]
    offsets, pos = [], 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln) + 1

    def eff_at(off):
        before = [d for o, d in dates if o < off]
        return before[-1] if before else (dates[0][1] if dates else None)

    in_sec, mode, eff = False, None, None
    for i, ln in enumerate(lines):
        h = _HEAD_RE.match(ln)
        if h and not _ROW_RE.match(ln):
            if _is_n500(h.group(1)):
                in_sec, mode, eff = True, None, eff_at(offsets[i])
                continue
            in_sec = False
        if not in_sec:
            continue
        mm = _MODE_RE.search(ln)
        if mm:
            mode = "out" if mm.group(1).lower() == "excluded" else "in"
            continue
        r = _ROW_RE.match(ln)
        if r and mode and eff and not ln.lower().startswith("sr."):
            events.append({"date": eff, "symbol": r.group(3),
                           "action": mode})
    return events


_REMARKS = {"inclusion revoked": "revoke_in", "exclusion revoked": "revoke_out",
            "inclusion": "in", "exclusion": "out"}


def parse_revocations(pdf_path: Path, t: str) -> list[dict]:
    """Revocation tables (Index | Security | Symbol | Remarks): a change
    announced earlier is cancelled ('Inclusion revoked' / 'Exclusion
    revoked') and sometimes another made instead ('Exclusion'). In the
    text layout the index name sits mid-group, so these are read as
    tables. Seen: IREDA's Nifty 500 inclusion revoked (Mar 2024),
    IDEA's exclusion revoked with PRSMJOHNSN excluded instead (Sep 2024)."""
    if not re.search(r"revok", t, re.I):
        return []
    dates = [_date(m) for m in _DATE_RE.finditer(t)]
    if not dates:
        return []
    eff = dates[0]
    import pdfplumber
    out, index = [], None
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables():
                for row in table:
                    cells = [re.sub(r"\s+", " ", c or "").strip() for c in row]
                    if len(cells) < 5:
                        continue
                    if cells[1]:
                        index = cells[1]
                    act = _REMARKS.get(cells[-1].lower())
                    if act and _is_n500(index or "") and cells[-2]:
                        out.append({"date": eff, "symbol": cells[-2],
                                    "action": act})
    return out


def parse_release(pdf_path: Path) -> list[dict]:
    t = text_of(pdf_path)
    ev = parse_text(t) + parse_revocations(pdf_path, t)
    for e in ev:
        e["file"] = pdf_path.name
    return ev


def parse_all() -> pd.DataFrame:
    rows = []
    for p in sorted((membership_dir() / "pdf").glob("*.pdf")):
        rows += parse_release(p)
    ev = pd.DataFrame(rows, columns=["date", "symbol", "action", "file"])
    if ev.empty:
        return ev
    ev["date"] = pd.to_datetime(ev["date"])
    # apply revocations: drop the announced change they cancel
    for kind, target in (("revoke_in", "in"), ("revoke_out", "out")):
        rv = ev[ev["action"] == kind]
        for sym, d in zip(rv["symbol"], rv["date"]):
            ev = ev[~((ev["symbol"] == sym) & (ev["action"] == target)
                      & (ev["date"] == d))]
    ev = ev[ev["action"].isin(["in", "out"])]
    from . import symbol_changes
    ev = symbol_changes.to_current(ev.drop_duplicates(["date", "symbol",
                                                       "action"]))
    return ev.sort_values(["date", "action", "symbol"]).reset_index(drop=True)


# ------------------------------------------------------------ 4. build
def build_membership(events: pd.DataFrame, current: set[str],
                     today: dt.date | None = None
                     ) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Walk back from today's list, undoing each change on its
    effective date (an 'in' on date d means: member from d; an 'out'
    means: member until the day before d). Returns
      membership: [symbol, start, end] — end exclusive, NaT = still in;
                  start NaT = member since before the first change seen
      check:      one row per change date: count before/after and any
                  inconsistency (an 'in' for a non-member, an 'out' for
                  someone already a member) — those mean a release was
                  missed or misread.
    Changes dated after `today` (announced, not yet effective) are
    returned in `check` but not applied."""
    today = pd.Timestamp(today or dt.date.today())
    mem = set(current)
    end: dict[str, pd.Timestamp] = {}
    spans: list[tuple] = []
    checks = []
    past = events[events["date"] <= today]
    for d, g in sorted(past.groupby("date"), key=lambda x: x[0],
                       reverse=True):
        ins = set(g.loc[g["action"] == "in", "symbol"])
        outs = set(g.loc[g["action"] == "out", "symbol"])
        after = len(mem)
        odd = sorted(ins - mem) + sorted(outs & mem)
        for s in ins & mem:                 # a span starts at d
            spans.append((s, d, end.pop(s, pd.NaT)))
        for s in outs - mem:                # a span ends at d
            end[s] = d
        mem = (mem - ins) | outs
        checks.append({"date": d.date(), "in": len(ins), "out": len(outs),
                       "members_after": after, "members_before": len(mem),
                       "problems": ", ".join(odd)})
    for s in mem:                           # members before the first change
        spans.append((s, pd.NaT, end.pop(s, pd.NaT)))
    m = pd.DataFrame(spans, columns=["symbol", "start", "end"])
    future = events[events["date"] > today]
    for d, g in future.groupby("date"):
        checks.append({"date": d.date(), "in": int((g["action"] == "in").sum()),
                       "out": int((g["action"] == "out").sum()),
                       "members_after": None, "members_before": None,
                       "problems": "announced, not yet effective"})
    return (m.sort_values(["symbol", "start"]).reset_index(drop=True),
            pd.DataFrame(checks).sort_values("date").reset_index(drop=True))


def members_on(membership: pd.DataFrame, date) -> set[str]:
    d = pd.Timestamp(date)
    m = membership
    ok = (m["start"].isna() | (m["start"] <= d)) & (m["end"].isna()
                                                    | (m["end"] > d))
    return set(m.loc[ok, "symbol"])


def save(membership: pd.DataFrame, universe_id: str = "nifty500") -> Path:
    from .data_ingest import write_parquet_atomic
    path = config.universe_dir(universe_id) / "membership.parquet"
    write_parquet_atomic(membership, path, index=False)
    return path


def load(universe_id: str = "nifty500") -> pd.DataFrame | None:
    path = config.universe_dir(universe_id) / "membership.parquet"
    return storage.read_parquet(path) if path.exists() else None


REFRESH_DAYS = 1      # daily, alongside the index list itself


def refresh(current: set[str], universe_id: str = "nifty500",
            years: int = 5, force: bool = False) -> str | None:
    """Weekly, from `update`: fetch new press releases, rebuild and
    save membership. Never raises (returns a message on failure); does
    nothing until `membership-fetch` has been run once."""
    listing = membership_dir() / "press_releases.csv"
    if not (membership_dir() / "pdf").exists():
        return None
    if (not force and listing.exists() and dt.datetime.now().timestamp()
            - listing.stat().st_mtime < REFRESH_DAYS * 86400):
        return None
    try:
        start = dt.date.today() - dt.timedelta(days=int(365.25 * years) + 60)
        rel = relevant(fetch_press_list(), start)
        download_releases(rel, progress=lambda m: None)
        ev = parse_all()
        m, check = build_membership(ev, current)
        past = check[check["members_after"].notna()]
        bad = past[(past["members_before"] != len(current))
                   | (past["problems"].fillna("") != "")]
        if not bad.empty:
            return ("membership not updated: the new releases don't add up "
                    "to 500 stocks — run `membership-build` to see why")
        save(m, universe_id)
        return None
    except Exception as exc:  # noqa: BLE001
        return f"membership refresh failed ({exc})"
