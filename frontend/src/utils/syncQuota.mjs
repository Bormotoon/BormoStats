export function quotaView(quota, elapsedMs) {
  const gap = quota?.interval_seconds;
  const wait = quota?.wait_seconds;
  const limit = gap > 0 ? `1 / ${gap} сек.` : "—";
  const unknown = { limit, text: "Нет данных", color: "text-slate-500" };
  if (!Number.isInteger(wait) || wait < 0 || !Number.isFinite(elapsedMs)) return unknown;
  if (wait === 0) return { limit, text: "Доступно", color: "text-green-800" };
  const seconds = wait - Math.floor(elapsedMs / 1000);
  if (seconds <= 0) return unknown;
  const time = [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, "0")).join(":");
  return { limit, text: `Доступно через ${time}`, color: "text-yellow-800" };
}
