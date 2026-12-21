/** A TradingView chart for an NSE symbol, or the ratio of two for a pair.
 *  TradingView writes '&' and '-' as '_' (M&M → NSE:M_M). */
const tv = (s: string) => "NSE:" + s.toUpperCase().replace(/[&-]/g, "_");

export function tradingViewUrl(symbol: string, other?: string): string {
  const sym = tv(symbol) + (other ? `/${tv(other)}` : "");
  return `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(sym)}`;
}
