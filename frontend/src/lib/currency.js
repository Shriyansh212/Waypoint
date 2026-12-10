// Money is stored and sent in US dollars (the planner's estimates and the saved demo trips are
// all USD) and shown to the traveller in rupees. One fixed rate converts between them: the
// amounts are estimates, so a live exchange rate would add precision nobody can rely on.
// Keep INR_PER_USD equal to backend/app/data/currency.py (a backend test checks it).
export const INR_PER_USD = 88;

export const usdToInr = (usd) => usd * INR_PER_USD;
/** Rupees typed by the traveller, as the dollars the API expects. */
export const inrToUsd = (inr) => Math.round((inr / INR_PER_USD) * 100) / 100;

const group = (n) => Math.round(n).toLocaleString("en-IN"); // 1,23,456

/** An exact amount, e.g. the budget the traveller typed: "₹50,000". */
export const formatRupees = (inr) => `₹${group(inr)}`;

/** A cost ESTIMATE given in dollars, shown as rounded rupees: "~₹1,230". */
export function formatEstimate(usd) {
  if (usd == null) return "unknown";
  if (usd === 0) return "free";
  const inr = usdToInr(usd);
  const step = inr < 100 ? 5 : 10; // finer than this would pretend to be a quote
  return `~${formatRupees(Math.max(step, Math.round(inr / step) * step))}`;
}
