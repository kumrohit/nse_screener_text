"""Zerodha equity-delivery cost model (Phase 4, 2026-12-14).

Statutory and broker charges for a retail delivery trade on NSE, from
Zerodha's charges page as recorded in the revamp plan (read 2026-12-12).
Rates live here with their source date; a change at Zerodha or in the
law is an edit to `RATES`.

Per side:
  brokerage            0 (delivery)
  STT                  0.1% of turnover, buy and sell
  NSE transaction      0.00307% of turnover
  SEBI turnover fee    ₹10 per crore (0.0001%)
  GST                  18% of (brokerage + SEBI fee + transaction charge)
  stamp duty           0.015% of turnover, buy only
  DP charge            ₹15.34 per scrip, sell only

Slippage is an ESTIMATE, not a charge: half the typical bid-ask spread,
tiered by the stock's 20-day median turnover (₹ crore). The tiers are a
documented assumption, overridable in `SLIPPAGE_TIERS`.
"""
from __future__ import annotations

RATES_SOURCE = "Zerodha charges page, equity delivery (read 2026-12-12)"
RATES = {
    "brokerage_pct": 0.0,
    "stt_pct": 0.1,
    "nse_txn_pct": 0.00307,
    "sebi_per_crore": 10.0,
    "gst_pct": 18.0,
    "stamp_buy_pct": 0.015,
    "dp_per_sell": 15.34,
}

# (minimum 20-day median turnover in ₹ crore, slippage % per side)
SLIPPAGE_TIERS = ((100.0, 0.03), (20.0, 0.06), (5.0, 0.12), (0.0, 0.25))
SLIPPAGE_UNKNOWN_PCT = 0.25


def slippage_pct(turnover_cr: float | None) -> float:
    if turnover_cr is None or turnover_cr != turnover_cr:      # NaN
        return SLIPPAGE_UNKNOWN_PCT
    for floor, pct in SLIPPAGE_TIERS:
        if turnover_cr >= floor:
            return pct
    return SLIPPAGE_UNKNOWN_PCT


def _side(value: float, buy: bool) -> dict:
    r = RATES
    brokerage = value * r["brokerage_pct"] / 100
    stt = value * r["stt_pct"] / 100
    txn = value * r["nse_txn_pct"] / 100
    sebi = value * r["sebi_per_crore"] / 1e7
    gst = (brokerage + sebi + txn) * r["gst_pct"] / 100
    stamp = value * r["stamp_buy_pct"] / 100 if buy else 0.0
    dp = 0.0 if buy else r["dp_per_sell"]
    total = brokerage + stt + txn + sebi + gst + stamp + dp
    return {"brokerage": brokerage, "stt": stt, "transaction": txn,
            "sebi": sebi, "gst": gst, "stamp": stamp, "dp": dp,
            "total": total}


def buy_charges(value: float) -> dict:
    return _side(value, True)


def sell_charges(value: float) -> dict:
    return _side(value, False)


def round_trip(value: float, turnover_cr: float | None = None) -> dict:
    """Charges + estimated slippage for buying and later selling `value`
    rupees of one stock (sell assumed at the same value)."""
    b, s = buy_charges(value), sell_charges(value)
    slip = 2 * value * slippage_pct(turnover_cr) / 100
    charges = b["total"] + s["total"]
    total = charges + slip
    entry = b["total"] + value * slippage_pct(turnover_cr) / 100
    return {"buy": round(b["total"], 2), "sell": round(s["total"], 2),
            "entry": round(entry, 2),
            "charges": round(charges, 2), "slippage": round(slip, 2),
            "total": round(total, 2),
            "pct": round(100 * total / value, 3) if value else 0.0}


def buy_cost_rate(turnover_cr: float | None = None) -> float:
    """Fraction of the order value paid on entry (charges + slippage),
    excluding the fixed DP charge (sell side only)."""
    b = buy_charges(1e6)["total"] / 1e6
    return b + slippage_pct(turnover_cr) / 100
