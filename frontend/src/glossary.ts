/** Short meanings for the terms the dashboard shows, for hover help.
 * Keys are matched case-insensitively against a column's label, so a new
 * table picks them up without changes. Keep each to a sentence or two. */
const G: Record<string, string> = {
  // prices and returns
  "close": "Last closing price (₹), adjusted for splits, bonuses and other corporate actions.",
  "day": "Change on the latest session: today's close versus the previous close.",
  "1m": "Return over the last 21 trading sessions, about one month.",
  "3m": "Return over the last 63 trading sessions, about three months.",
  "return": "Percentage change in price over the period shown.",
  "from 52w high": "How far the price is below its highest close of the last 52 weeks. 0% means it is at the high.",
  "vs ema50": "How far the close is above (+) or below (−) its 50-day exponential moving average, a common trend line.",
  "rsi": "Relative Strength Index (14 days), 0 to 100. Above 70 is often read as overbought, below 30 as oversold.",
  "vol×": "Today's volume divided by its 20-day average. 2× means twice the usual volume.",
  "vs index": "The stock's return minus the benchmark index's return over the same period. Positive means it beat the index; it strips out the market's own move.",
  "vs sector": "The stock's move minus the median move of its sector that day (or what the index move implies, for sectors with few stocks). What's left is the part specific to this stock.",
  "abnormal": "The stock's move minus what its sector (or the index) did that day: the stock-specific part of the move.",
  "industry": "NSE's industry classification. NSE Full and the ETF list don't carry one.",
  "sector": "NSE's industry classification of the stock.",
  // watchlist and sizing
  "since tag": "Return from the close on the day you added it to the watchlist to the latest close.",
  "tagged": "The day you added it to the watchlist.",
  "to stop": "How far the price is above your stop loss. Negative means it has closed below it.",
  "stop": "Your stop-loss price: exit if the stock closes below it.",
  "initial stop": "Stop-loss price at entry, usually two ATRs below the entry price.",
  "days": "Trading days since entry, or since the first cohort, depending on the table.",
  "shares": "Number of shares to buy so that hitting the stop loses about the risk you set.",
  "units": "Number of contracts or units to buy for this position.",
  "value": "Position size in rupees: shares × price.",
  "% cap": "Position value as a share of your capital.",
  "risk": "Rupees lost if the stop is hit: (entry − stop) × shares.",
  "round trip": "Estimated cost to buy and sell, with Zerodha's brokerage, STT, exchange and GST charges, stamp duty and DP fee.",
  "lot value": "Value of one futures lot at today's price.",
  "r": "Result in R, where 1R is the amount risked (entry minus initial stop). +2R means twice what was risked was made.",
  "mean r": "Average result per trade in R (multiples of the amount risked).",
  "win": "Share of trades that closed with a profit.",
  "stopped": "Share of trades that ended on their stop loss.",
  "vs hold": "This rule's average result minus simply holding for the same period.",
  // backtest and evidence
  "hold": "How many trading sessions each event is held.",
  "events": "Times the screen fired, at most once per stock per cooldown period.",
  "net return": "Average return per event after estimated trading costs.",
  "universe avg": "Average return of every stock in the universe over the same dates: the baseline the screen has to beat.",
  "excess (mean)": "Average of (event's net return minus the universe average on the same dates). Positive means the screen added something.",
  "excess (median)": "The middle value of the excess returns: less swayed by a few big winners than the mean.",
  "hit rate": "Share of events (or cohorts) that beat the universe average after costs.",
  "5–95% range": "Bootstrap range for the mean excess: if it is entirely above zero, the edge is unlikely to be luck.",
  "worst 5%": "Average result of the worst 5% of events: what a bad outcome looked like.",
  "worst": "The low point: for a watched stock, its worst return since you tagged it; in results tables, the single worst trade.",
  "best": "The high point: for a watched stock, its best return since you tagged it; in results tables, the single best trade.",
  "forward": "Cohorts tracked from the day they were created, out of sample. Replay cohorts (r) are re-run from past dates and don't count toward a verdict.",
  "20-bar excess": "Average excess return of tracked cohorts 20 sessions after entry, after costs: the out-of-sample result.",
  "backtest": "The same screen's 20-session excess return in the historical backtest (in sample).",
  "verdict": "Under EVIDENCE_PROTOCOL.md: retain, watch (hit rate below 45%), retire (average excess below zero), or not enough evidence (fewer than 6 cohorts or 90 days).",
  "needs": "What's missing before a verdict: more forward cohorts, more days, or both.",
  "cohort": "A screen's matches on one day, frozen and followed forward with equal weights.",
  "names": "Number of stocks in the cohort.",
  "entry": "Watchlist: the close on the day you tagged it. Cohorts: the date it was bought, at the open after the screen ran.",
  "hold now": "Cohort's return to date if still held, after costs.",
  "missed": "The one condition this stock failed.",
  // pairs
  "z now": "How many standard deviations the price spread is from its average. Beyond ±2 is the entry signal; back near 0 is the exit.",
  "half-life": "Typical number of days for the spread to close half its gap back to the average. Shorter is better for trading.",
  "q": "False-discovery-adjusted p-value across every pair tested. Below 0.05 means the link is unlikely to be chance even after testing thousands of pairs.",
  "eg p": "Engle–Granger cointegration test p-value for this pair alone. Low means the two prices tend to move together.",
  "β held": "Whether the hedge ratio stayed stable out of sample.",
  "coint held": "Whether the pair stayed cointegrated in the out-of-sample period.",
  "revert in": "Share of past signals in the formation period where the spread returned to its average.",
  "revert out": "Share of signals after the formation period (out of sample) where the spread returned to its average.",
  "gap p95": "95th-percentile overnight gap of the spread: how far it can jump while you can't trade.",
  "short / long": "Which leg to short and which to buy when the spread is stretched.",
  "exit": "Spread level at which the trade is closed.",
  "setup": "Whether the stock still meets the screen it was tagged from.",
  "setup broken": "The stock no longer meets every condition of the screen you added it from, so the reason you picked it has gone (for example, it fell back below the breakout level or volume dried up). Not a sell signal by itself: check the chart and your stop.",
  // global markets
  "corr": "Correlation of daily returns with Nifty 50 over the last year, −1 to +1. Measured both against Nifty the same day and the next session; the stronger is shown (see Timing).",
  "beta": "Nifty 50's average % move for a 1% move in this market, over the last year. Indicative, not a forecast.",
  "timing": "When the link shows up in Nifty. Same day: it moves with Nifty during Indian hours (Asia, Europe, the rupee). Next session: it settles after Nifty closes, so it shows up in the next day's open (the US).",
  "week": "Change over the last 5 sessions.",
  "month": "Change over the last 21 sessions.",
};

export function define(label: string): string | undefined {
  return G[label.trim().toLowerCase()];
}

/** Hover text for a watchlist setup: the meaning plus which conditions fail. */
export function setupTip(conditions: { english: string; holds: boolean | null }[], screen?: string | null): string {
  const failing = conditions.filter((c) => c.holds === false).map((c) => `✗ ${c.english}`);
  return [G["setup broken"], screen ? `Screen: ${screen}` : "", failing.length ? `No longer true:\n${failing.join("\n")}` : ""]
    .filter(Boolean).join("\n\n");
}
