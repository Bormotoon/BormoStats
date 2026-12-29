const units = {
  "пакетов": "Пакеты", "частей": "Части",
  batch: "Пакеты", batches: "Пакеты", sku: "Товары", day: "Дни", days: "Дни",
  campaign: "Кампании", campaigns: "Кампании", page: "Страницы", pages: "Страницы",
  rows: "Строки", report: "Отчёты", reports: "Отчёты",
};

export function ozonProgress(ds) {
  if (ds.completed_units == null) return "";
  const total = ds.total_units == null ? "" : ` из ${ds.total_units}`;
  return `${units[ds.unit_type] || "Обработано"} · ${ds.completed_units}${total}`;
}

export function moscowTime(value) {
  if (!value) return "—";
  // Local ClickHouse values are already in Moscow time. Job timestamps carry UTC offsets.
  const text = String(value).replace(" ", "T");
  const instant = new Date(/[Zz]|[+-]\d\d:\d\d$/.test(text) ? text : text + "+03:00");
  if (!Number.isFinite(instant.getTime())) return "—";
  return new Intl.DateTimeFormat("ru-RU", {
    timeZone: "Europe/Moscow", day: "2-digit", month: "2-digit",
    year: "numeric", hour: "2-digit", minute: "2-digit",
  }).format(instant) + " МСК";
}
