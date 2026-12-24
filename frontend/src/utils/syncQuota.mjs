export function localTime(iso, now = Date.now()) {
  const date = new Date(iso);
  const today = date.toDateString() === new Date(now).toDateString();
  return date.toLocaleString("ru-RU", {
    ...(today ? {} : { day: "2-digit", month: "2-digit" }),
    hour: "2-digit", minute: "2-digit",
  });
}

export function quotaWaitMs(quota) {
  if (Number.isInteger(quota?.wait_seconds)) return quota.wait_seconds * 1000;
  return Date.parse(quota?.next_allowed_at) - Date.parse(quota?.server_now);
}

export function quotaView(quota, elapsedMs) {
  const { interval_seconds: interval, server_now, next_allowed_at, queue_size: count, reason } = quota || {};
  const limit = interval > 0 ? `1 / ${interval} сек.` : "—";
  const unknown = { limit, text: "Нет данных", color: "text-slate-500" };
  if (!Number.isFinite(elapsedMs)) return unknown;
  const redisOnly = quota && "wait_seconds" in quota && !server_now;
  const now = redisOnly ? elapsedMs : Date.parse(server_now) + elapsedMs;
  const next = redisOnly ? quotaWaitMs(quota) : next_allowed_at ? Date.parse(next_allowed_at) : null;
  if (!Number.isFinite(now) || Number.isNaN(next)) return unknown;
  if (redisOnly) {
    if (next === 0) return { limit, text: "Доступно", color: "text-green-800" };
    if (next <= now) return unknown;
  } else if (!Number.isInteger(count) || count < 0) return unknown;
  const suffix = count ? ` · в очереди ${count}` : "";
  if (next > now) {
    const seconds = Math.ceil((next - now) / 1000);
    const timer = [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, "0")).join(":");
    const limited = reason === "rate_limited";
    return {
      limit,
      text: (limited ? `Ограничение до ${localTime(next, now)}` : redisOnly ? `Доступно через ${timer}` : timer) + suffix,
      color: limited ? "text-orange-800" : "text-yellow-800",
    };
  }
  // Only a new server snapshot can confirm that a previously busy slot is free.
  if (next > Date.parse(server_now) || reason) return unknown;
  return count
    ? { limit, text: `В очереди ${count}`, color: "text-yellow-800" }
    : { limit, text: "Доступно", color: "text-green-800" };
}
