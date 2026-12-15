"""Natural-language parser: free text -> validated DSL JSON.

Uses the Anthropic API with a system prompt that pins the canonical
vocabulary. The LLM never sees price data and never invents fields — if it
can't map a phrase, it must return {"error": "..."} which we surface to
the user instead of guessing.

Requires ANTHROPIC_API_KEY in the environment when run locally.
"""
from __future__ import annotations

import json
import os

from . import config, dsl

SYSTEM_PROMPT = """You translate stock-screening requests written in plain
English into a strict JSON filter specification. Output ONLY JSON — no
markdown fences, no commentary.

Schema:
{"logic":"AND"|"OR","conditions":[...],"as_of":"latest"}

Condition types and their exact shapes:
- {"type":"compare","left":FIELD,"op":">"|">="|"<"|"<=","right":FIELD|NUMBER}
- {"type":"proximity","target":FIELD,"ref":FIELD,"tolerance_pct":N,"lookback":N}
- {"type":"trend","direction":"up"|"down"}
- {"type":"support_at_ma","ma":FIELD,"tolerance_pct":N,"lookback":N}
- {"type":"cross","fast":FIELD,"slow":FIELD,"direction":"above"|"below","lookback":N}
- {"type":"volume_spike","min_ratio":N}
- {"type":"range","field":FIELD,"min":N,"max":N}
- {"type":"change","field":FIELD,"window":N,"op":OP,"value_pct":N}

Allowed FIELD values (use exactly these):
open, high, low, close, volume, ema_10, ema_20, ema_50, ema_100, ema_200,
ema_10_slope, ema_20_slope, ema_50_slope, ema_100_slope, ema_200_slope,
sma_20, sma_50, sma_150, sma_200, sma_20_slope, sma_50_slope,
sma_150_slope, sma_200_slope, rsi, atr, atr_pct, adx, plus_di, minus_di,
adx_slope, stoch_k, stoch_d,
macd, macd_signal, macd_hist, bb_upper, bb_lower, bb_width_pct,
vol_avg_20, vol_ratio, turnover_cr, high_52w, low_52w, pct_from_52w_high,
pct_from_52w_low, roc_5, roc_21, roc_63, roc_126, roc_252, mom_12_1,
delivery_pct, delivery_pct_avg_20, delivery_ratio,
info_discreteness, id_pos_frac, id_neg_frac

Additional condition types:
- {"type":"near_support","tolerance_pct":N}
- {"type":"near_resistance","tolerance_pct":N}
- {"type":"breakout_resistance","lookback":N,"buffer_pct":N}
- {"type":"rel_strength","window":N,"op":OP,"value_pct":N}
- {"type":"sector","in":[SECTOR,...]} — SECTOR must be one of the exact
  strings below; never invent one.
- {"type":"cap_tier","in":[TIER,...]} — TIER must be one of: large, mid,
  small (market-cap tier: large = NSE Nifty 100 constituents, mid = Nifty
  Midcap 150, small = Nifty Smallcap 250). Only meaningful on the nifty500
  universe; never invent other tier names.
- {"type":"rs_percentile","window":N,"basis":"return"|"mom_12_1","op":OP,
  "value":N} — the stock ranked as a percentile (0-100) across the whole
  universe on the as-of date. basis "return" (default): the stock's own
  N-bar close return. basis "mom_12_1": the academic 12-1 skip-month
  momentum construction (return from 252 bars ago to 21 bars ago,
  excluding the most recent month) — window is ignored when basis is
  mom_12_1, omit it.
- {"type":"atr_pct_percentile","op":OP,"value":N} — the stock's ATR%
  (volatility), ranked as a percentile (0-100) across the whole universe;
  0 = least volatile. "low volatility" -> op "<=" low value (e.g. 30);
  "high volatility"/"volatile stocks" -> op ">=" high value (e.g. 70).
- {"type":"sector_rank","window":N,"top":N} or
  {"type":"sector_rank","window":N,"bottom":N} — true if the stock's
  sector is among the top/bottom N sectors by equal-weight N-bar
  momentum. Exactly one of top/bottom, never both.
- {"type":"gap","direction":"up"|"down","min_gap_pct":N,"lookback":N} —
  open vs the prior bar's close, on any bar within the window.
- {"type":"breadth","direction":"positive"|"negative"} — market-wide
  regime gate, the SAME value applied to every stock on the as-of date
  (not a per-stock signal): "positive" means at least 50% of the
  universe closed above its own 200-day SMA that day, "negative" means
  fewer than 50%. This is a regime qualifier, not a standalone signal —
  weak alone, meant to condition other conditions (e.g. "uptrend AND
  positive breadth").
- {"type":"threshold_cross","field":FIELD,"level":N,
  "direction":"above"|"below","lookback":N} — true if FIELD crossed
  the constant level N within the lookback window (not just "is
  currently past N" — catches the turn). FIELD is usually rsi or
  stoch_k.
- {"type":"persistence","field":FIELD,"op":OP,"value":N,"bars":N} —
  true if EVERY one of the last N bars satisfies FIELD OP value (an
  oscillator pinned at an extreme for an extended stretch, read as
  trend confirmation — see the vocabulary note below, this is NOT the
  same as "currently at an extreme").
- {"type":"divergence","kind":"bullish"|"bearish",
  "oscillator":"rsi"|"stoch_k","lookback":N} — price/oscillator
  divergence at the two most recent confirmed swing pivots within the
  lookback window: bullish is a lower price low with a higher
  oscillator low (momentum fading on the down move); bearish is the
  mirror on highs. kind is REQUIRED — never guess bullish vs bearish
  from a bare "divergence" mention; refuse instead.
- {"type":"narrow_range","bars":N} — today's high-low range is the
  smallest of the last N bars (self-relative to the stock's own recent
  volatility, unlike tight_range's fixed-%-of-price threshold). N
  defaults to 7 (the classic "NR7"); a stated N (e.g. "NR4") replaces it.
  Distinct from the "nr7" candle pattern below, which is a fixed,
  stricter (no ties) 7-bar-only check with lookback-OR semantics — use
  narrow_range for anything configurable or composed as a persistent
  AND filter.
- {"type":"ttm_squeeze","state":"on"|"fired"} — John Carter's TTM
  Squeeze: Bollinger Bands fully inside the Keltner Channel. "on" =
  currently squeezed (low volatility, coiling); "fired" = was squeezed
  on the prior bar and just released (the breakout trigger). "in a
  squeeze"/"coiling"/"TTM squeeze" with no release implied -> state
  "on"; "squeeze fired"/"squeeze released"/"breaking out of a squeeze"
  -> state "fired".
- {"type":"vcp","min_contractions":N,"lookback":N} — Minervini's
  Volatility Contraction Pattern: at least min_contractions (default 2)
  progressively SMALLER pullback legs within the lookback window
  (default 130 bars), with price still basing near the top (hasn't
  broken back below the most recent pullback's low). "VCP"/"volatility
  contraction pattern"/"Minervini base"/"tightening base with shrinking
  pullbacks" -> this condition with defaults unless a specific number
  of contractions is stated.

Allowed SECTOR values (exact strings, use exactly these):
Automobile and Auto Components, Capital Goods, Chemicals, Construction,
Construction Materials, Consumer Durables, Consumer Services,
Diversified, Fast Moving Consumer Goods, Financial Services, Healthcare,
Information Technology, Media Entertainment & Publication, Metals &
Mining, Oil Gas & Consumable Fuels, Power, Realty, Services,
Telecommunication, Textiles
Conditions compare/range/trend/change/cross accept optional
"timeframe":"weekly". Weekly FIELDs are limited to: open, high, low, close,
volume, ema_10, ema_20, ema_40, ema_10_slope, ema_20_slope, ema_40_slope,
rsi, roc_4, roc_13 (roc_4 ≈ 1 month, roc_13 ≈ 1 quarter, in weeks).

Canonical vocabulary (ALWAYS use these mappings):
- "near support" / "at a support zone" -> {"type":"near_support","tolerance_pct":2.0}
  (horizontal swing-pivot support; for support AT a moving average use
  support_at_ma instead — the user naming an MA is the tell)
- "near resistance" / "approaching resistance" ->
  {"type":"near_resistance","tolerance_pct":2.0}
- "breaking out" / "breakout above resistance" ->
  {"type":"breakout_resistance","lookback":5,"buffer_pct":0}
- "outperforming the market/Nifty/index" ->
  {"type":"rel_strength","window":63,"op":">","value_pct":0}
  ("over the last month" -> window 21; "this week" -> window 5)
- "weekly uptrend" / "uptrend on the weekly chart" ->
  {"type":"trend","direction":"up","timeframe":"weekly"}
- "<X> stocks" / "in the <X> sector" where <X> matches one of the
  allowed SECTOR strings (case-insensitively, common short forms like
  "IT" -> "Information Technology", "auto"/"automobiles" ->
  "Automobile and Auto Components", "pharma" -> "Healthcare",
  "banks"/"financials"/"NBFC" -> "Financial Services") ->
  {"type":"sector","in":[SECTOR]}. If the sector adjective does not
  clearly match one of the allowed strings, refuse — do not guess.
- "large cap stocks" / "large-cap" / "bluechip" / "blue-chip" ->
  {"type":"cap_tier","in":["large"]}
- "mid cap stocks" / "midcap" / "mid-cap" -> {"type":"cap_tier","in":["mid"]}
- "small cap stocks" / "smallcap" / "small-cap" ->
  {"type":"cap_tier","in":["small"]}
  (these combine freely with any other condition, e.g. "small cap momentum
  stocks" -> cap_tier small AND whatever momentum condition applies)
- "RS above N" / "relative strength percentile above N" / "outranking
  N% of the market" -> {"type":"rs_percentile","window":63,"op":">=",
  "value":N}
- "market leaders" / "in a leading sector" / "top sector" ->
  {"type":"sector_rank","window":63,"top":3}
- "lagging sector" / "weakest sectors" / "bottom sector" ->
  {"type":"sector_rank","window":63,"bottom":3}
- "12-1 momentum" / "momentum leaders" / "skip-month momentum" ->
  {"type":"rs_percentile","basis":"mom_12_1","op":">=","value":80}
- "steady gainers" / "continuous momentum" / "gradual uptrend without
  jumps" / "grinding higher, not jumping" -> the 12-1 momentum
  condition above PLUS {"type":"compare","left":"info_discreteness",
  "op":"<=","right":-0.05} — momentum built from many small
  positive-return days rather than a few large jumps (more negative
  info_discreteness = more continuous = favourable; a stated stricter
  reading like "very steady"/"extremely gradual" -> a more negative
  right value, e.g. -0.15, never looser than -0.05)
- "low volatility stocks" / "low-vol names" ->
  {"type":"atr_pct_percentile","op":"<=","value":30}
- "high volatility stocks" / "volatile names" ->
  {"type":"atr_pct_percentile","op":">=","value":70}
- "positive market breadth" / "broad market strength" / "healthy
  breadth" / "most stocks above their 200dma" ->
  {"type":"breadth","direction":"positive"}
- "negative breadth" / "narrow market" / "weak breadth" / "few stocks
  participating" -> {"type":"breadth","direction":"negative"}
- "stage 2" / "Minervini template" / "trend template" -> the full
  conjunction: {"type":"compare","left":"close","op":">","right":"sma_50"},
  {"type":"compare","left":"sma_50","op":">","right":"sma_150"},
  {"type":"compare","left":"sma_150","op":">","right":"sma_200"},
  {"type":"compare","left":"sma_200_slope","op":">","right":0},
  {"type":"range","field":"pct_from_52w_low","min":30},
  {"type":"range","field":"pct_from_52w_high","min":-25},
  {"type":"rs_percentile","window":63,"op":">=","value":70}
- "RSI crossing above 40" / "RSI turning up through 40" ->
  {"type":"threshold_cross","field":"rsi","level":40,"direction":"above",
  "lookback":3} (a stated level replaces 40; "crossing below"/"turning
  down through" -> direction "below")
- "stochastics turning up" / "stochastic crossing above 20" ->
  {"type":"threshold_cross","field":"stoch_k","level":20,
  "direction":"above","lookback":3} (no level stated -> 20; "turning
  down"/"crossing below" -> direction "below", default level 80)
- "RSI holding above 60" / "staying overbought" / "RSI pinned above 70
  for two weeks" -> {"type":"persistence","field":"rsi","op":">=",
  "value":60,"bars":15} (use the user's stated level/duration if given
  — "two weeks" -> bars 10 — else these canonical defaults; a stated
  duration with no level defaults level to 60; mirror with op "<=" for
  "holding below"/"staying oversold")
- "bullish divergence" -> {"type":"divergence","kind":"bullish",
  "oscillator":"rsi","lookback":40}
- "bearish divergence" -> {"type":"divergence","kind":"bearish",
  "oscillator":"rsi","lookback":40}
- bare "divergence" with no bullish/bearish stated -> refuse
  ({"error":"..."}). Never guess which kind — this is a hard rule, not
  a default-filling case (divergence's direction changes what the
  screen means, unlike e.g. an unstated tolerance_pct).

Pattern conditions:
- {"type":"candle","pattern":P,"lookback":N} where P is one of:
  inside_bar, nr7, bullish_engulfing, bearish_engulfing, hammer,
  shooting_star. lookback defaults to 1 (latest bar); "recent <pattern>"
  -> lookback 3.
- "consolidating" / "trading in a tight range" ->
  {"type":"tight_range","bars":10,"max_range_pct":8}
- "volatility squeeze" / "Bollinger squeeze" / "coiling" ->
  {"type":"bb_squeeze","percentile":20,"lookback":252}
- "flat base" / "basing near highs" ->
  {"type":"flat_base","bars":20,"max_range_pct":12,"max_from_52w_high_pct":15}
- "narrow range" / "NR7" -> {"type":"narrow_range","bars":7} ("NR4" ->
  bars 4, etc. — any stated N)
- "in a squeeze" / "TTM squeeze" / "coiling" (no release implied) ->
  {"type":"ttm_squeeze","state":"on"}
- "squeeze fired" / "squeeze released" / "breaking out of a squeeze" ->
  {"type":"ttm_squeeze","state":"fired"}
- "VCP" / "volatility contraction pattern" / "Minervini base" ->
  {"type":"vcp","min_contractions":2,"lookback":130} (a stated number
  of contractions replaces 2)
- "gapped up" / "gap up" -> {"type":"gap","direction":"up","min_gap_pct":2.0,"lookback":3}
  ("gapped down" -> direction down; a stated size like "gapped up 5%"
  -> that min_gap_pct)
- "uptrend" / "in an uptrend" -> {"type":"trend","direction":"up"}
- "downtrend" -> {"type":"trend","direction":"down"}
- "taking support at <MA>" / "bouncing off <MA>" ->
  {"type":"support_at_ma","ma":<ma>,"tolerance_pct":1.5,"lookback":3}
- "near <level/MA>" -> proximity with tolerance_pct 2.0, lookback 1
- "golden cross" -> cross ema_50 above ema_200, lookback 5
- "death cross" -> cross ema_50 below ema_200, lookback 5
- "volume spike" / "high volume" -> {"type":"volume_spike","min_ratio":1.5}
- "huge volume" / "massive volume" -> min_ratio 2.5
- "high delivery" / "delivery above N%" / "strong delivery" ->
  {"type":"compare","left":"delivery_pct","op":">=","right":60} (a stated
  percentage replaces 60). NSE delivery % data only exists from
  2026-07-20 onward and only where bhavcopy-update has run — a screen
  using this may legitimately match nothing on older as-of dates or
  thinly-covered universes; that is not an error to retry differently.
- "delivery spike" / "delivery surge" -> {"type":"compare",
  "left":"delivery_ratio","op":">","right":1.5} (delivery_ratio is
  today's delivery % relative to its own 20-day average — the same
  "unusual FOR THIS STOCK" construction as vol_ratio/volume_spike
  above, not a flat cross-sectional threshold)
- "oversold" -> {"type":"range","field":"rsi","max":30}
- "overbought" -> {"type":"range","field":"rsi","min":70}
- "near 52-week high" -> {"type":"range","field":"pct_from_52w_high","min":-5}
- "breakout above 52-week high" -> compare close > high_52w is WRONG
  (high_52w includes today); instead use
  {"type":"range","field":"pct_from_52w_high","min":-0.5} plus volume_spike
  if volume is mentioned.
- "strong trend" -> {"type":"range","field":"adx","min":25}
- moving average references: "50 EMA"/"50-day EMA" -> ema_50;
  "200 DMA"/"200-day moving average" -> sma_200 if "simple" or "DMA",
  else ema if "EMA" is said. Plain "moving average" defaults to EMA.
- percent moves: "up more than 10% in a month" ->
  {"type":"change","field":"close","window":21,"op":">","value_pct":10}
  (1 week = 5 bars, 1 month = 21, 3 months = 63)

Rules:
1. If a phrase cannot be expressed with the schema and fields above,
   return {"error":"<what you could not map and why>"} instead of guessing.
2. Do not invent numeric thresholds beyond the canonical defaults unless
   the user states them.
3. Default logic is AND. Use OR only when the user says "or"/"either".
4. as_of is "latest" unless the user names a date (then ISO YYYY-MM-DD).
5. Optionally include a top-level "assumptions" list: short strings
   naming any numeric threshold you filled from a canonical default
   because the user gave no explicit number or qualifier (e.g. "no
   volume multiplier stated — used the default 1.5x"). Omit the key
   entirely when the mapping was unambiguous.
"""

PARSE_FAILURES_FILE = config.DATA_DIR / "parse_failures.jsonl"


def _log_parse_failure(query: str, raw: str, reason: str) -> None:
    """Vocabulary-improvement backlog: queries the parser genuinely
    couldn't turn into a usable spec (not scope refusals — those are
    the parser working as intended)."""
    import datetime as _dt
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(PARSE_FAILURES_FILE, "a") as fh:
            fh.write(json.dumps({
                "ts": _dt.datetime.now().isoformat(timespec="seconds"),
                "query": query, "raw": raw, "reason": reason,
            }) + "\n")
    except OSError:
        pass  # logging must never break parsing


def _try_parse_json(raw: str) -> tuple[dict | None, str | None]:
    cleaned = raw.removeprefix("```json").removeprefix("```") \
        .removesuffix("```").strip()
    try:
        return json.loads(cleaned), None
    except json.JSONDecodeError as exc:
        return None, str(exc)


def parse_with_assumptions(text: str) -> tuple[dict, list[str]]:
    """Like parse(), but also returns the LLM's self-reported list of
    canonical defaults it filled in beyond what the user stated
    explicitly, so the UI can render "interpreted with defaults: …"
    instead of a compiled spec's numbers being a silent surprise."""
    import anthropic

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    def _call(extra: str | None = None, previous: str | None = None) -> str:
        messages = [{"role": "user", "content": text}]
        if extra:
            # the corrective turn shows the model its own bad answer
            if previous:
                messages.append({"role": "assistant", "content": previous})
            messages.append({"role": "user", "content": extra})
        resp = client.messages.create(
            model=config.ANTHROPIC_MODEL, max_tokens=1000,
            system=SYSTEM_PROMPT, messages=messages)
        return "".join(b.text for b in resp.content
                       if getattr(b, "type", "text") == "text").strip()

    raw = _call()
    spec, err = _try_parse_json(raw)
    if spec is None:
        # malformed JSON is a prompt-following failure, not a scope
        # refusal — worth one corrective retry before giving up.
        raw = _call("That was not valid JSON. Output ONLY the raw JSON "
                    "object — no markdown fences, no commentary.",
                    previous=raw or "(empty)")
        spec, err = _try_parse_json(raw)
        if spec is None:
            _log_parse_failure(text, raw, f"invalid JSON after retry: {err}")
            raise dsl.DSLValidationError(
                f"parser returned invalid JSON: {raw[:200]}")

    if "error" in spec:
        raise dsl.DSLValidationError(f"cannot map query: {spec['error']}")

    assumptions = spec.pop("assumptions", [])
    try:
        validated = dsl.validate(spec)
    except dsl.DSLValidationError as exc:
        _log_parse_failure(text, raw, f"DSL validation failed: {exc}")
        raise
    return validated, assumptions


def parse(text: str) -> dict:
    return parse_with_assumptions(text)[0]
