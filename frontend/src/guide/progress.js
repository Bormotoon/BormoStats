export const COMPLETED_KEY = "bormostats_completed_tours";

export const TOUR_PAGES = [
  "rnp",
  "dashboard",
  "sales",
  "economics",
  "finance",
  "cashflow",
  "balance",
  "stocks",
  "funnel",
  "ads",
  "reviews",
  "kpis",
  "pnl",
  "taxes",
  "abcXyz",
  "salesMonthly",
  "pricing",
  "pim",
  "history",
  "integrations",
  "repricer",
  "bidder",
  "watermarks",
  "taskRuns",
  "adminActions",
  "system",
  "settings",
];

function defaultStorage() {
  try {
    return globalThis.localStorage;
  } catch {
    return null;
  }
}

export function getCompletedTours(validPages = null, storage = defaultStorage()) {
  if (!storage) return [];
  try {
    const raw = storage.getItem(COMPLETED_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const allowed = validPages ? new Set(validPages) : null;
    const seen = new Set();
    const result = [];
    for (const item of parsed) {
      if (typeof item !== "string") continue;
      if (allowed && !allowed.has(item)) continue;
      if (seen.has(item)) continue;
      seen.add(item);
      result.push(item);
    }
    return result;
  } catch {
    return [];
  }
}

export function markTourCompleted(page, validPages = null, storage = defaultStorage()) {
  if (typeof page !== "string") return getCompletedTours(validPages, storage);
  if (validPages && !validPages.includes(page)) return getCompletedTours(validPages, storage);
  const current = getCompletedTours(validPages, storage);
  if (current.includes(page)) return current;
  const next = [...current, page];
  try {
    storage?.setItem(COMPLETED_KEY, JSON.stringify(next));
  } catch {
    // Storage can be disabled; keep in-memory state working.
  }
  return next;
}

export function resetCompletedTours(storage = defaultStorage()) {
  try {
    storage?.removeItem(COMPLETED_KEY);
  } catch {
    // Storage can be disabled.
  }
  return [];
}
