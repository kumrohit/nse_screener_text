"""Stock-specific events (2026-12-15): what happened to *this* company
that could move its price, and the days it moved far more than its
market and sector explain.

Two halves:

1. Filed events, fetched from NSE for the whole market by date range
   (one request covers every company, so `update` keeps them current
   cheaply) and kept in one store, data/events/events.parquet:
     announcement   corporate filings (results, ratings, orders, fund
                    raising, management changes, penalties, ...), each
                    classified into a category and an importance
     calendar       board meetings / results dates, including upcoming
     bulk_deal,
     block_deal     large trades with the counterparty named
     insider        SEBI PIT disclosures (promoter/director buys, sells,
                    pledges)
     fno_ban        days a stock was in the F&O ban period
   plus corporate actions already in the corporate-actions store
   (dividends, splits, bonuses, demergers), read in place.

2. Unusual moves, computed from the panels (no network): a stock's
   daily return minus its sector's median return that day (or minus
   beta x the benchmark when the sector is too small), scaled by that
   abnormal return's own trailing 60-day volatility; and volume against
   its 50-day median. A day is flagged when the abnormal return is at
   least 2% and either |z| >= 3 or volume >= 6x, and
   linked to any event filed that day or the trading day before (most
   filings land after the close).

NSE's website API isn't documented and its field names have changed
over time, so every parser here accepts the known spellings and keeps
the row (with what it could read) rather than dropping it. Fetch
failures are recorded per source in data/events/status.json and never
break `update`.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
import time
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import config, storage

COLUMNS = ["uid", "symbol", "date", "time", "source", "category",
           "importance", "title", "detail", "url", "value_cr", "fetched_at"]
IMPORTANCE = ("high", "medium", "low")
WINDOW_DAYS = 30            # NSE date-range queries are chunked to this
# NSE's deals API returns at most 70 rows a request (seen 2026-12-18: a
# 10-day query came back with 70 rows covering only its first day), so
# deals are fetched one trading day at a time and a day that hits the
# cap is reported as possibly cut off.
DEALS_ROW_CAP = 70
BIG_DEAL_CR = 100           # deals this size (rupees crore) are high importance
MOVE_Z = 3.0                # |abnormal return| in its own trailing sds
MOVE_MIN_ABS = 0.02         # ... and at least 2% abnormal
VOLUME_SPIKE = 6.0          # volume / 50-day median, with the same 2% abnormal move
# Tuned 2026-12-18 on Jan-Dec 2026 Nifty 500 data: z >= 3 and 2% alone
# flags a median 8 stocks a day, 38% of them with a medium/high filing
# that day or the day before (17% on calm days); volume >= 4x on its own
# added 4,352 flags at a 30% filing rate and tripled the noise.
ABN_WINDOW = 60
MIN_SECTOR = 5              # sector median needs this many stocks that day

_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 "
                   "Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/companies-listing/"
               "corporate-filings-announcements",
}
API = "https://www.nseindia.com/api"


def store_path():
    return config.DATA_DIR / "events" / "events.parquet"


def status_path():
    return config.DATA_DIR / "events" / "status.json"


# ------------------------------------------------------------------ classification
# Classification v2 (2026-12-18, after the first year of real filings).
# NSE files every announcement under its own subject taxonomy ("Credit
# Rating- Revision", "Bagging/Receiving of orders/contracts", "Trading
# Window", ...), so the subject decides first. Only generic subjects
# ("Updates", "Press Release", "Outcome of Board Meeting", ...) fall
# through to the summary text. Rules: (category, importance, pattern);
# first match wins.
CLASSIFIER_VERSION = 3     # 3: deal importance by size (>= BIG_DEAL_CR is high)

def _rules(rows):
    return [(c, i, re.compile(p, re.I)) for c, i, p in rows]


# routine filings, decided on the subject alone whatever the summary says
_NOISE_TITLES = re.compile(
    r"trading window|newspaper|certificate under sebi|regulation 74|"
    r"monitoring agency|statement of deviation|shareholders? meeting|"
    r"esop|esos|esps|analysts?/institutional|investor meet|con\. ?call|"
    r"committee meeting|amendment to (?:aoa|moa)|compliance certificate|"
    r"loss of share certificate|duplicate share|record date for|"
    r"closure of trading window|change of (?:name|address)|"
    r"intimation of (?:agm|egm)|postal ballot|book closure|"
    r"copy of (?:annual report|notice)|annual report|integrated filing.*governance|"
    r"reconciliation of share capital|shareholding pattern|"
    r"spurt in volume|price movement|clarification|news verification|"
    r"rumou?r verification|structural digital database|options to purchase|"
    r"corrigendum|address change|name change|registrar|^incorporation", re.I)

# subjects too generic to classify on their own
_GENERIC_TITLES = re.compile(
    r"^(?:general )?updates?$|^press release|^outcome of board meeting|"
    r"^board meeting|^disclosure of material issue|^others?$|^agreements?$",
    re.I)

_TITLE_RULES = _rules([
    ("results", "high", r"integrated filing.*financial|^financial results|"
     r"^(?:audited|unaudited) (?:financial )?results"),
    ("rating", "high", r"credit rating.*revision|rating.*(?:upgrade|downgrade)"),
    ("rating", "medium", r"credit rating"),
    ("m&a", "high", r"amalgamation|merger|scheme of arrangement|open offer|"
     r"demerger|delisting"),
    ("m&a", "medium", r"^acquisition|sale or disposal|other restructuring|"
     r"slump sale|joint venture|diversification|disinvestment"),
    ("agreement", "medium", r"strategic, technical|tie[- ]?up|collaboration"),
    ("stake_change", "medium", r"sebi takeover|substantial acquisition"),
    ("default", "high", r"insolvency|defaults? on payment|delay.*payment of "
     r"(?:interest|principal)|winding up"),
    ("regulatory", "high", r"fraud|arrest|forensic audit|\bsearch\b|\braid\b"),
    ("regulatory", "medium", r"action\(?s?\)? (?:taken|initiated)|orders passed|"
     r"pendency of litigation|penalt|delay.*fines|key licen[cs]es|"
     r"regulatory approvals"),
    ("management", "high", r"resignation of (?:the )?statutory auditor"),
    ("management", "medium", r"resignation|cessation|change in management|"
     r"change in director|change in auditors|appointment|retirement|"
     r"change in (?:company secretary|kmp)|demise"),
    ("orders", "medium", r"bagging|receiving of orders|awarding of order|"
     r"order(?:s)? (?:received|win)"),
    ("operations", "medium", r"capacity addition|commencement of commercial|"
     r"commencement of (?:production|operations)|new product|launch"),
    ("disruption", "high", r"strike|lockout|disturbance|disruption of operations|"
     r"closure of operations|suspension of operations"),
    ("buyback", "high", r"buy ?back"),
    ("fund_raising", "medium", r"\bqip\b|qualified institution|preferential|"
     r"rights issue|fund ?rais|issue of securities"),
    ("fund_raising", "low", r"allotment of securities"),
    ("pledge", "medium", r"pledge|encumbrance"),
    ("corporate_action", "medium", r"dividend|bonus|split|sub-division"),
    ("presentation", "low", r"investor presentation"),
])

# summary-text rules, used for generic subjects
_DETAIL_RULES = _rules([
    ("regulatory", "high", r"penalt|show[- ]cause|sebi (?:order|adjudicat)|"
     r"enforcement directorate|search (?:and|&) seizure|raid|fraud|forensic|"
     r"tax demand|demand (?:notice|order)"),
    ("default", "high", r"default|insolven|\bnclt\b|\bcirp\b|winding up"),
    ("disruption", "high", r"\bfire\b|explosion|accident|shut ?down|strike|"
     r"lock[- ]?out|cyber|ransomware|outage|force majeure"),
    ("results", "high", r"financial results?|quarterly results?|audited|"
     r"unaudited"),
    ("rating", "high", r"rating.*(?:upgrade|downgrade|revis)|"
     r"(?:upgrade|downgrade)d?.*rating"),
    ("rating", "medium", r"credit rating|rating(?:s)? (?:action|reaffirm)"),
    ("m&a", "high", r"amalgamat|merger|demerger|scheme of arrangement|"
     r"open offer"),
    ("m&a", "medium", r"acqui|divest|stake sale|slump sale|joint venture"),
    ("management", "high", r"resignation.*(?:statutory auditor|chief executive|"
     r"\bceo\b|chief financial|\bcfo\b|managing director)"),
    ("buyback", "high", r"buy[- ]?back"),
    ("orders", "medium", r"\border|contract|letter of (?:award|intent)|"
     r"\bloa\b|\bloi\b|bagged|secured"),
    ("fund_raising", "medium", r"\bqip\b|preferential|rights issue|fund ?rais|"
     r"warrants?|non[- ]convertible|\bncds?\b|debentures?"),
    ("pledge", "medium", r"pledge|encumbranc"),
    ("guidance", "medium", r"business update|operational update|"
     r"production (?:update|numbers)|sales (?:update|numbers)|guidance|"
     r"(?:interest|lending|deposit) rates?|\bmclr\b"),
    ("operations", "medium", r"capacity|commission(?:ed|ing)|commercial "
     r"production|launch"),
    ("management", "medium", r"resignation|cessation|appointment"),
    ("corporate_action", "medium", r"dividend|bonus|split|record date"),
])

# what a generic subject means when its summary matches nothing
_GENERIC_FALLBACK = _rules([
    ("press_release", "medium", r"^press release"),
    ("board_meeting", "medium", r"board meeting"),
    ("agreement", "low", r"agreement"),
])


def classify(title: str, detail: str = "") -> tuple[str, str]:
    """(category, importance) of a filing. NSE's own subject decides
    unless it's generic; routine subjects are noise whatever the
    summary says. Unknown filings are ('other', 'low')."""
    title = (title or "").strip()
    detail = detail or ""
    if _NOISE_TITLES.search(title):
        return "noise", "low"
    if not _GENERIC_TITLES.search(title):
        for category, importance, rx in _TITLE_RULES:
            if rx.search(title):
                if category == "rating":
                    return _rating(title, detail, importance)
                return category, importance
    # generic subject (or an unmapped one): read the summary
    text = detail if _GENERIC_TITLES.search(title) else f"{title} {detail}"
    for category, importance, rx in _DETAIL_RULES:
        if rx.search(text):
            if category == "rating":
                return _rating(title, detail, importance)
            return category, importance
    for category, importance, rx in _GENERIC_FALLBACK:
        if rx.search(title):
            return category, importance
    if re.search(r"general updates?", title, re.I):
        return "noise", "low"
    return "other", "low"


def _rating(title: str, detail: str, importance: str) -> tuple[str, str]:
    both = f"{title} {detail}"
    if re.search(r"upgrad|downgrad|revis|watch|negative|positive", both, re.I) \
            and not re.search(r"outlook.*stable.*reaffirm", both, re.I):
        return "rating", "high"
    return "rating", "medium"


def classify_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Re-classify announcement rows in bulk (each distinct subject and
    summary pair once), and re-grade deals by size."""
    deals = df["source"].isin(["bulk_deal", "block_deal"])
    if deals.any():
        df = df.copy()
        v = pd.to_numeric(df.loc[deals, "value_cr"], errors="coerce").fillna(0)
        df.loc[deals, "importance"] = np.where(
            v >= BIG_DEAL_CR, "high", np.where(v >= 10, "medium", "low"))
    ann = df["source"] == "announcement"
    if not ann.any():
        return df
    pairs = df.loc[ann, ["title", "detail"]].fillna("")
    uniq = pairs.drop_duplicates()
    labels = {(t, d): classify(t, d) for t, d in uniq.itertuples(index=False)}
    out = [labels[(t, d)] for t, d in pairs.itertuples(index=False)]
    df = df.copy()
    df.loc[ann, "category"] = [c for c, _ in out]
    df.loc[ann, "importance"] = [i for _, i in out]
    return df


_CALENDAR_IMPORTANCE = [
    ("results", "high", r"result"),
    ("buyback", "high", r"buy ?back"),
    ("fund_raising", "medium", r"fund|preferential|qip|rights|warrant|debenture"),
    ("corporate_action", "medium", r"bonus|split|dividend"),
    ("m&a", "high", r"amalgamat|merger|demerger|scheme|acqui"),
]


def classify_calendar(purpose: str) -> tuple[str, str]:
    for category, importance, pat in _CALENDAR_IMPORTANCE:
        if re.search(pat, purpose or "", re.I):
            return category, importance
    return "board_meeting", "medium"


# ------------------------------------------------------------------ parsing helpers
def _first(row: dict, *keys, default=None):
    for k in keys:
        v = row.get(k)
        if v not in (None, "", "-", "NA", "N.A."):
            return v
    return default


def _when(value) -> tuple[pd.Timestamp | None, str | None]:
    """NSE writes dates as '15-Dec-2026', '15-DEC-2026 18:45:12',
    '2026-12-15 18:45:12' or '15/12/2026'. Returns (day, 'HH:MM' or None)."""
    if value in (None, "", "-"):
        return None, None
    ts = pd.to_datetime(str(value).strip(), errors="coerce", dayfirst=True,
                        format="mixed")
    if ts is pd.NaT or pd.isna(ts):
        return None, None
    ts = ts.tz_localize(None) if ts.tzinfo else ts
    has_time = bool(re.search(r"\d{1,2}:\d{2}", str(value)))
    return ts.normalize(), (ts.strftime("%H:%M") if has_time else None)


def _num(value) -> float | None:
    try:
        v = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return v if np.isfinite(v) else None


def _uid(source: str, *parts) -> str:
    h = hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:16]
    return f"{source}:{h}"


def _records(payload) -> list[dict]:
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for key in ("data", "rows", "result"):
            if isinstance(payload.get(key), list):
                return [r for r in payload[key] if isinstance(r, dict)]
    return []


def _frame(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=COLUMNS)
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"]).astype("datetime64[ns]")
    df["value_cr"] = pd.to_numeric(df["value_cr"], errors="coerce")
    return df.dropna(subset=["symbol", "date"])


def parse_announcements(payload, fetched_at: str) -> pd.DataFrame:
    rows = []
    for r in _records(payload):
        symbol = _first(r, "symbol", "sm_symbol", "Symbol")
        day, hhmm = _when(_first(r, "an_dt", "sort_date", "exchdisstime",
                                 "dt", "date", "broadcastDate"))
        title = str(_first(r, "desc", "subject", "Subject", default="")).strip()
        detail = str(_first(r, "attchmntText", "details", "text",
                            default="")).strip()
        category, importance = classify(title, detail)
        seq = _first(r, "seq_id", "seqId")
        rows.append({
            "uid": f"ann:{seq}" if seq else _uid("ann", symbol, day, title,
                                                  detail[:80]),
            "symbol": str(symbol).strip().upper() if symbol else None,
            "date": day, "time": hhmm, "source": "announcement",
            "category": category, "importance": importance,
            "title": title or "Announcement", "detail": detail[:600],
            "url": _first(r, "attchmntFile", "attachment", "pdf"),
            "value_cr": None, "fetched_at": fetched_at})
    return _frame(rows)


def parse_calendar(payload, fetched_at: str) -> pd.DataFrame:
    rows = []
    for r in _records(payload):
        symbol = _first(r, "symbol", "bm_symbol", "Symbol")
        day, _ = _when(_first(r, "date", "bm_date", "meetingDate"))
        purpose = str(_first(r, "purpose", "bm_purpose", default="Board meeting"))
        desc = str(_first(r, "bm_desc", "desc", "description", default=""))
        category, importance = classify_calendar(f"{purpose} {desc}")
        rows.append({
            "uid": _uid("cal", symbol, day, purpose),
            "symbol": str(symbol).strip().upper() if symbol else None,
            "date": day, "time": None, "source": "calendar",
            "category": category, "importance": importance,
            "title": f"Board meeting: {purpose}".strip(),
            "detail": desc[:600], "url": None, "value_cr": None,
            "fetched_at": fetched_at})
    return _frame(rows)


class UnexpectedResponse(RuntimeError):
    """NSE answered, but not with the data asked for (an HTML page, an
    error object): reported per source instead of counting as 0 rows."""


_DEAL_KEYS = {"date": ("BD_DT_DATE", "date", "Date", "mTIMESTAMP"),
              "symbol": ("BD_SYMBOL", "symbol", "Symbol"),
              "clientname": ("BD_CLIENT_NAME", "clientName", "Client Name"),
              "buy": ("BD_BUY_SELL", "buySell", "Buy / Sell"),
              "quantity": ("BD_QTY_TRD", "qty", "Quantity Traded"),
              "trade": ("BD_TP_WATP", "watp", "Trade Price / Wght. Avg. Price")}


def parse_deals(text, kind: str, fetched_at: str) -> pd.DataFrame:
    """NSE's bulk/block deals, as JSON ({"data": [{BD_DT_DATE, BD_SYMBOL,
    BD_CLIENT_NAME, BD_BUY_SELL, BD_QTY_TRD, BD_TP_WATP, ...}]}) or as
    the CSV download (Date, Symbol, Security Name, Client Name, Buy /
    Sell, Quantity Traded, Trade Price / Wght. Avg. Price, Remarks).
    Raises UnexpectedResponse for anything else, so a blocked request
    shows up as an error rather than as a quiet day."""
    body = ""
    if isinstance(text, (dict, list)):
        payload = text
    else:
        body = (text or "").lstrip("﻿").strip()
        if not body:
            return _frame([])
        payload = None
        if body[:1] in "[{":
            try:
                payload = json.loads(body)
            except ValueError as exc:
                raise UnexpectedResponse(f"unreadable JSON: {body[:120]!r}") from exc
    if payload is not None:
        recs = _records(payload)
        if not recs and isinstance(payload, dict) and payload and "data" not in payload:
            raise UnexpectedResponse(f"no deal data in {str(payload)[:120]!r}")
        if not recs:
            return _frame([])
        raw = pd.DataFrame([{k: _first(r, *keys) for k, keys in _DEAL_KEYS.items()}
                            for r in recs])
        return _deal_rows(raw, {k: k for k in _DEAL_KEYS}, kind, fetched_at)
    if body.lower().startswith(("<!doctype", "<html")):
        raise UnexpectedResponse(f"an HTML page, not deals: {body[:120]!r}")
    try:
        raw = pd.read_csv(io.StringIO(body), dtype=str)
    except (pd.errors.EmptyDataError, pd.errors.ParserError) as exc:
        raise UnexpectedResponse(f"unreadable CSV: {body[:120]!r}") from exc
    raw.columns = [re.sub(r"[\s\"]", "", c).lower() for c in raw.columns]
    col = {k: next((c for c in raw.columns if c.startswith(k)), None) for k in
           ("date", "symbol", "clientname", "buy", "quantity", "trade")}
    if not len(raw):
        return _frame([])
    if col["date"] is None or col["symbol"] is None:
        raise UnexpectedResponse(f"CSV without date/symbol columns: {list(raw.columns)[:6]}")
    return _deal_rows(raw, col, kind, fetched_at)


def _deal_rows(raw: pd.DataFrame, col: dict, kind: str, fetched_at: str) -> pd.DataFrame:
    rows = []
    label = "Bulk deal" if kind == "bulk_deal" else "Block deal"
    for _, r in raw.iterrows():
        day, _ = _when(r.get(col["date"]))
        symbol = str(r.get(col["symbol"], "") or "").strip().upper()
        side = str(r.get(col["buy"], "") or "").strip().upper()
        qty = _num(r.get(col["quantity"]))
        px = _num(r.get(col["trade"]))
        client = str(r.get(col["clientname"], "") or "").strip()
        value = qty * px / 1e7 if qty and px else None
        verb = "bought" if side.startswith("B") else "sold" if side.startswith("S") else side
        title = (f"{label}: {client or 'a client'} {verb} "
                 f"{_fmt_qty(qty)} shares" + (f" @ ₹{px:,.2f}" if px else ""))
        rows.append({
            "uid": _uid(kind, symbol, day, client, side, qty, px),
            "symbol": symbol or None, "date": day, "time": None,
            "source": kind, "category": "deal",
            "importance": ("high" if (value or 0) >= BIG_DEAL_CR
                           else "medium" if (value or 0) >= 10 else "low"),
            "title": title, "detail": "", "url": None, "value_cr": value,
            "fetched_at": fetched_at})
    return _frame(rows)


def parse_insider(payload, fetched_at: str) -> pd.DataFrame:
    rows = []
    for r in _records(payload):
        symbol = _first(r, "symbol", "Symbol")
        day, _ = _when(_first(r, "acqtoDt", "acqfromDt", "date", "intimDt",
                              "tdpDate"))
        who = str(_first(r, "acqName", "personName", "name", default="")).strip()
        category_of = str(_first(r, "personCategory", "category", default="")).strip()
        kind = str(_first(r, "tdpTransactionType", "transactionType",
                          "acqMode", default="")).strip()
        qty = _num(_first(r, "secAcq", "noOfShareAcq", "quantity"))
        value = _num(_first(r, "secVal", "value"))
        value_cr = value / 1e7 if value else None
        promoter = bool(re.search(r"promoter", category_of, re.I))
        pledge = bool(re.search(r"pledge|invoc", kind, re.I))
        sell = bool(re.search(r"sell|sale|dispos", kind, re.I))
        importance = ("high" if promoter and (pledge or (value_cr or 0) >= 5)
                      else "medium" if promoter or (value_cr or 0) >= 1 else "low")
        title = (f"Insider ({category_of or 'person'}): {who or 'unnamed'} "
                 f"{kind.lower() or 'traded'} {_fmt_qty(qty)} shares").strip()
        rows.append({
            "uid": _uid("pit", symbol, day, who, kind, qty, value),
            "symbol": str(symbol).strip().upper() if symbol else None,
            "date": day, "time": None, "source": "insider",
            "category": "pledge" if pledge else ("insider_sell" if sell else "insider_buy"),
            "importance": importance, "title": title,
            "detail": str(_first(r, "acqMode", "remarks", default=""))[:300],
            "url": _first(r, "xbrl", "attachment"), "value_cr": value_cr,
            "fetched_at": fetched_at})
    return _frame(rows)


def parse_fno_ban(csv_text: str, day: dt.date, fetched_at: str) -> pd.DataFrame:
    """fo_secban_DDMMYYYY.csv: a title line, then '1,SYMBOL' rows."""
    rows = []
    for line in csv_text.strip().splitlines()[1:]:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2 and parts[1] and parts[0].isdigit():
            rows.append({
                "uid": _uid("ban", parts[1], day), "symbol": parts[1].upper(),
                "date": pd.Timestamp(day), "time": None, "source": "fno_ban",
                "category": "fno_ban", "importance": "high",
                "title": "In the F&O ban period (no new positions)",
                "detail": "Market-wide position limit above 95%: only "
                          "position-reducing F&O trades allowed.",
                "url": None, "value_cr": None, "fetched_at": fetched_at})
    return _frame(rows)


def _fmt_qty(q) -> str:
    if not q:
        return "?"
    if q >= 1e7:
        return f"{q / 1e7:.2f} cr"
    if q >= 1e5:
        return f"{q / 1e5:.2f} lakh"
    return f"{q:,.0f}"


# ------------------------------------------------------------------ NSE client
class NSEClient:
    """requests session with NSE's cookie warm-up (the same approach the
    corporate-actions fetcher already uses from your machine)."""

    def __init__(self, session=None, pause: float = 0.4):
        import requests
        self.s = session or requests.Session()
        self.pause = pause
        self._warm = False

    def _warm_up(self):
        if self._warm:
            return
        try:
            self.s.get("https://www.nseindia.com", headers=_HEADERS, timeout=20)
        except Exception:  # noqa: BLE001 — NSE may refuse yet set cookies
            pass
        self._warm = True

    def get(self, url: str, params: dict | None = None, as_json: bool = True,
            referer: str | None = None):
        self._warm_up()
        headers = {**_HEADERS, **({"Referer": referer} if referer else {})}
        for attempt in range(2):
            resp = self.s.get(url, params=params, headers=headers, timeout=30)
            if resp.status_code in (401, 403) and attempt == 0:
                self._warm = False          # stale cookies: warm up again
                self._warm_up()
                continue
            resp.raise_for_status()
            time.sleep(self.pause)
            if not as_json:
                return resp.text
            try:
                return resp.json()
            except ValueError as exc:
                raise RuntimeError(f"NSE returned non-JSON for {url}") from exc
        raise RuntimeError(f"NSE refused {url}")


def _fetch_deals(source: str, start: dt.date, end: dt.date, client, now: str
                 ) -> pd.DataFrame:
    """One weekday per request (see DEALS_ROW_CAP). Days that come back
    at the cap are listed in the frame's attrs['truncated_days']."""
    option = "bulk_deals" if source == "bulk_deal" else "block_deals"
    frames, capped = [], []
    day = start
    while day <= end:
        if day.weekday() < 5:
            df = parse_deals(client.get(
                f"{API}/historicalOR/bulk-block-short-deals",
                {"optionType": option, "from": _dmy(day), "to": _dmy(day)},
                as_json=False,
                referer="https://www.nseindia.com/report-detail/"
                        "display-bulk-and-block-deals"), source, now)
            if len(df) >= DEALS_ROW_CAP:
                capped.append(str(day))
            if not df.empty:
                frames.append(df)
        day += dt.timedelta(days=1)
    out = pd.concat(frames, ignore_index=True) if frames else _frame([])
    out.attrs["truncated_days"] = capped
    return out


def _windows(start: dt.date, end: dt.date, days: int = WINDOW_DAYS):
    cur = start
    while cur <= end:
        stop = min(end, cur + dt.timedelta(days=days - 1))
        yield cur, stop
        cur = stop + dt.timedelta(days=1)


def _dmy(d: dt.date) -> str:
    return d.strftime("%d-%m-%Y")


def fetch_source(source: str, start: dt.date, end: dt.date,
                 client: NSEClient) -> pd.DataFrame:
    now = dt.datetime.now().isoformat(timespec="seconds")
    frames = []
    if source == "fno_ban":
        day = start
        while day <= end:
            if day.weekday() < 5:
                url = (f"https://nsearchives.nseindia.com/archives/fo/sec_ban/"
                       f"fo_secban_{day.strftime('%d%m%Y')}.csv")
                try:
                    frames.append(parse_fno_ban(client.get(url, as_json=False),
                                                day, now))
                except Exception:  # noqa: BLE001 — holidays have no file
                    pass
            day += dt.timedelta(days=1)
        return pd.concat(frames, ignore_index=True) if frames else _frame([])
    if source in ("bulk_deal", "block_deal"):
        return _fetch_deals(source, start, end, client, now)
    for a, b in _windows(start, end):
        if source == "announcement":
            frames.append(parse_announcements(client.get(
                f"{API}/corporate-announcements",
                {"index": "equities", "from_date": _dmy(a), "to_date": _dmy(b)}), now))
        elif source == "calendar":
            frames.append(parse_calendar(client.get(
                f"{API}/event-calendar",
                {"index": "equities", "from_date": _dmy(a), "to_date": _dmy(b)}), now))
        elif source == "insider":
            frames.append(parse_insider(client.get(
                f"{API}/corporates-pit",
                {"index": "equities", "from_date": _dmy(a), "to_date": _dmy(b)}), now))
        else:
            raise ValueError(f"unknown source {source!r}")
    frames = [f for f in frames if not f.empty]
    return pd.concat(frames, ignore_index=True) if frames else _frame([])


SOURCES = ("announcement", "calendar", "bulk_deal", "block_deal", "insider",
           "fno_ban")


# ------------------------------------------------------------------ store
def _reclassify_if_stale(df: pd.DataFrame) -> pd.DataFrame:
    """Rows filed under an older classifier get the current rules once
    (and are saved), so a rule fix never needs a refetch."""
    status = read_status()
    if status.get("_classifier") == CLASSIFIER_VERSION or df.empty:
        return df
    df = classify_frame(df)
    storage.write_parquet_atomic(df, store_path(), index=False)
    status["_classifier"] = CLASSIFIER_VERSION
    storage.write_json_atomic(status_path(), status, indent=1)
    return df


def load(symbols=None, start=None, end=None) -> pd.DataFrame:
    path = store_path()
    if not path.exists():
        return _frame([])
    df = _reclassify_if_stale(storage.read_parquet(path))
    if symbols is not None:
        df = df[df["symbol"].isin(set(symbols))]
    if start is not None:
        df = df[df["date"] >= pd.Timestamp(start)]
    if end is not None:
        df = df[df["date"] <= pd.Timestamp(end)]
    return df


def save_merged(new: pd.DataFrame) -> int:
    """Upsert by uid; returns how many rows were new."""
    path = store_path()
    new = new.drop_duplicates("uid", keep="last") if not new.empty else new
    old = storage.read_parquet(path) if path.exists() else _frame([])
    before = set(old["uid"]) if not old.empty else set()
    both = pd.concat([f for f in (old, new) if not f.empty] or [old],
                     ignore_index=True)
    both = both.drop_duplicates("uid", keep="last").sort_values(
        ["date", "symbol"]).reset_index(drop=True)
    storage.write_parquet_atomic(both, path, index=False)
    return int((~new["uid"].isin(before)).sum()) if not new.empty else 0


def read_status() -> dict:
    p = status_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def refresh(days_back: int = 7, days_ahead: int = 60,
            today: dt.date | None = None, client: NSEClient | None = None,
            sources=SOURCES) -> dict:
    """Fetch the last `days_back` days of every source (and the next
    `days_ahead` days of the calendar) and merge them into the store.
    One source failing never stops the others; each result is recorded
    in status.json. Returns {source: rows added | 'error: ...'}."""
    today = today or dt.date.today()
    client = client or NSEClient()
    status = read_status()
    report = {}
    for source in sources:
        start = today - dt.timedelta(days=days_back)
        end = today + dt.timedelta(days=days_ahead) if source == "calendar" else today
        try:
            df = fetch_source(source, start, end, client)
            capped = df.attrs.get("truncated_days", [])
            added = save_merged(df)
            report[source] = (added if not capped else
                              f"{added} new; {len(capped)} day(s) hit NSE's "
                              f"{DEALS_ROW_CAP}-row cap and may be incomplete: "
                              f"{', '.join(capped[:5])}")
            status[source] = {"ok": True, "at": dt.datetime.now().isoformat(
                timespec="seconds"), "rows": int(len(df)), "added": added,
                "window": [str(start), str(end)],
                **({"warning": f"{len(capped)} day(s) at the {DEALS_ROW_CAP}-row cap"}
                   if capped else {})}
        except Exception as exc:  # noqa: BLE001 — recorded, never fatal
            report[source] = f"error: {exc}"
            prev = status.get(source, {})
            status[source] = {**prev, "ok": False, "error": str(exc)[:300],
                              "failed_at": dt.datetime.now().isoformat(
                                  timespec="seconds")}
    storage.write_json_atomic(status_path(), status, indent=1)
    return report


def corporate_action_events(symbols=None) -> pd.DataFrame:
    """Ex-dates from the corporate-actions store, as events."""
    if not config.CORP_ACTIONS_STORE.exists():
        return _frame([])
    ca = storage.read_parquet(config.CORP_ACTIONS_STORE)
    if symbols is not None:
        ca = ca[ca["symbol"].isin(set(symbols))]
    rows = []
    for r in ca.itertuples(index=False):
        subject = str(getattr(r, "subject", "") or "")
        category, importance = classify(subject)
        if category in ("other", "noise"):
            category, importance = "corporate_action", "low"
        if re.search(r"demerger|spin", subject, re.I):
            category, importance = "m&a", "high"
        elif re.search(r"bonus|split|sub-division", subject, re.I):
            importance = "medium"
        elif re.search(r"dividend", subject, re.I):
            importance = "low"
        rows.append({"uid": _uid("ca", r.symbol, r.ex_date, subject),
                     "symbol": r.symbol, "date": r.ex_date, "time": None,
                     "source": "corporate_action", "category": "corporate_action"
                     if category not in ("m&a",) else category,
                     "importance": importance, "title": f"Ex-date: {subject}",
                     "detail": "", "url": None, "value_cr": None,
                     "fetched_at": None})
    return _frame(rows)


def for_symbol(symbol: str, start=None, end=None) -> pd.DataFrame:
    df = pd.concat([f for f in (load([symbol], start, end),
                                corporate_action_events([symbol]))
                    if not f.empty] or [_frame([])], ignore_index=True)
    if start is not None:
        df = df[df["date"] >= pd.Timestamp(start)]
    if end is not None:
        df = df[df["date"] <= pd.Timestamp(end)]
    order = {k: i for i, k in enumerate(IMPORTANCE)}
    return (df.assign(_imp=df["importance"].map(order))
              .sort_values(["date", "_imp"], ascending=[False, True])
              .drop(columns="_imp").reset_index(drop=True))


# ------------------------------------------------------------------ unusual moves
@dataclass
class MoveFrames:
    ret: pd.DataFrame          # daily returns, dates x symbols
    expected: pd.DataFrame     # sector median (or beta x market) that day
    abnormal: pd.DataFrame     # ret - expected
    z: pd.DataFrame            # abnormal / trailing 60-day std (shifted)
    vol_ratio: pd.DataFrame    # volume / trailing 50-day median (shifted)
    gap: pd.DataFrame          # open / previous close - 1
    basis: pd.DataFrame        # "sector" or "market" per cell


def move_frames(panels: dict[str, pd.DataFrame], universe: pd.DataFrame,
                benchmark: pd.Series | None) -> MoveFrames:
    """Wide abnormal-return frames for every symbol at once. Sector
    median excludes nothing (with >= MIN_SECTOR names one stock barely
    moves it); where the sector is thinner, beta x benchmark is used,
    with beta from the trailing 250 days (1.0 until there's enough)."""
    close = pd.DataFrame({s: p["close"] for s, p in panels.items()})
    opn = pd.DataFrame({s: p["open"] for s, p in panels.items() if "open" in p})
    vol = pd.DataFrame({s: p["volume"] for s, p in panels.items() if "volume" in p})
    close = close.sort_index()
    ret = close.pct_change(fill_method=None)
    ind = (universe.set_index("symbol")["industry"]
           if "industry" in universe.columns else pd.Series(dtype=object))
    sector_of = pd.Series({s: ind.get(s) for s in ret.columns})
    expected = pd.DataFrame(np.nan, index=ret.index, columns=ret.columns)
    basis = pd.DataFrame("market", index=ret.index, columns=ret.columns)
    for sector, members in sector_of.dropna().groupby(sector_of.dropna()):
        cols = list(members.index)
        sub = ret[cols]
        med = sub.median(axis=1)
        enough = sub.notna().sum(axis=1) >= MIN_SECTOR
        fill = pd.DataFrame(np.repeat(med.to_numpy()[:, None], len(cols), 1),
                            index=ret.index, columns=cols)
        expected.loc[enough, cols] = fill.loc[enough]
        basis.loc[enough, cols] = "sector"
    if benchmark is not None and len(benchmark) > 1:
        rm = benchmark.sort_index().pct_change(fill_method=None).reindex(ret.index)
        cov = ret.rolling(250, min_periods=60).cov(rm)
        var = rm.rolling(250, min_periods=60).var()
        beta = cov.div(var, axis=0).shift(1).fillna(1.0).clip(-1, 3)
        market = beta.mul(rm, axis=0)
    else:
        market = pd.DataFrame(0.0, index=ret.index, columns=ret.columns)
    expected = expected.where(expected.notna(), market)
    abnormal = ret - expected
    sd = abnormal.rolling(ABN_WINDOW, min_periods=20).std().shift(1)
    z = abnormal / sd.where(sd > 0)
    vmed = vol.sort_index().rolling(50, min_periods=20).median().shift(1)
    vol_ratio = (vol.sort_index() / vmed.where(vmed > 0)).reindex(
        index=ret.index, columns=ret.columns)
    gap = (opn.sort_index() / close.shift(1) - 1).reindex(
        index=ret.index, columns=ret.columns)
    return MoveFrames(ret, expected, abnormal, z, vol_ratio, gap, basis)


def flag_moves(f: MoveFrames, symbol: str, start=None) -> pd.DataFrame:
    """One row per unusual day for `symbol`."""
    if symbol not in f.ret.columns:
        return pd.DataFrame()
    df = pd.DataFrame({"ret": f.ret[symbol], "expected": f.expected[symbol],
                       "abnormal": f.abnormal[symbol], "z": f.z[symbol],
                       "vol_ratio": f.vol_ratio[symbol], "gap": f.gap[symbol],
                       "basis": f.basis[symbol]})
    if start is not None:
        df = df[df.index >= pd.Timestamp(start)]
    return df[_hit(df)]


def _hit(df: pd.DataFrame) -> pd.Series:
    big = df["abnormal"].abs() >= MOVE_MIN_ABS
    return ((big & (df["z"].abs() >= MOVE_Z))
            | (big & (df["vol_ratio"] >= VOLUME_SPIKE))).fillna(False)


def movers_on(f: MoveFrames, day=None, limit: int = 20,
              symbols=None) -> pd.DataFrame:
    """The day's most stock-specific moves across the market."""
    day = pd.Timestamp(day) if day is not None else f.ret.index.max()
    if day not in f.ret.index:
        day = f.ret.index[f.ret.index <= day].max()
    row = pd.DataFrame({"ret": f.ret.loc[day], "expected": f.expected.loc[day],
                        "abnormal": f.abnormal.loc[day], "z": f.z.loc[day],
                        "vol_ratio": f.vol_ratio.loc[day], "gap": f.gap.loc[day],
                        "basis": f.basis.loc[day]})
    if symbols is not None:
        row = row[row.index.isin(set(symbols))]
    row = row[_hit(row)].copy()
    row["rank"] = row["z"].abs().fillna(0) + 0.25 * row["vol_ratio"].fillna(0)
    return row.sort_values("rank", ascending=False).head(limit).assign(date=day)


def link_events(moves: pd.DataFrame, events: pd.DataFrame,
                calendar: pd.DatetimeIndex) -> dict:
    """{move date: [event uids]} — events dated on the move day or on
    the trading day before it (filings mostly arrive after the close)."""
    out = {}
    if not len(moves.index) or events.empty:   # (an index-only frame is "empty")
        return out
    cal = calendar.sort_values()
    for day in moves.index:
        pos = cal.searchsorted(day)
        prev = cal[pos - 1] if pos > 0 else day - pd.Timedelta(days=3)
        win = events[(events["date"] >= prev) & (events["date"] <= day)]
        # prefer real news over ex-dates and noise
        win = win[win["importance"] != "low"]
        out[day] = list(win["uid"])
    return out
