import { useEffect, useMemo, useState } from "react";
import { Plus, Trash, UploadSimple, ShieldCheck, Megaphone, ShoppingBag } from "@phosphor-icons/react";
import { getApiBase, getApiKey, getSettings, request } from "../../utils/api.js";
import { isoDay, marketplaceName, nullableMoneyFmt, nullableNumberFmt, ruDate } from "../../utils/formats.js";
import MetricCard from "../MetricCard.jsx";
import DataTable from "../DataTable.jsx";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";

const KIND_META = {
  external_ad: { label: "Внешняя реклама", variant: "info" },
  self_buyout: { label: "Самовыкуп", variant: "warning" },
};

const inputCls =
  "w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)]";

export default function SkuAdjustmentsTab({
  canEdit,
  marketplace,
  accountId,
  dateFrom,
  dateTo,
  accounts = [],
  onChanged,
}) {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [kindFilter, setKindFilter] = useState("");

  const defaultMp = marketplace && marketplace !== "all" ? marketplace : (accounts[0]?.marketplace || "wb");
  const defaultAid =
    accountId ||
    accounts.find((a) => a.marketplace === defaultMp)?.account_id ||
    "default";

  const [form, setForm] = useState({
    marketplace: defaultMp,
    account_id: defaultAid,
    product_id: "",
    offer_id: "",
    size: "",
    event_date: dateTo || isoDay(0),
    kind: "external_ad",
    channel: "",
    qty: "1",
    unit_buyout_rub: "",
    extra_cost_rub: "0",
    total_amount_rub: "",
    comment: "",
  });

  useEffect(() => {
    setForm((prev) => {
      const nextMp = marketplace && marketplace !== "all" ? marketplace : prev.marketplace;
      const matchingAcc = accounts.find((a) => a.marketplace === nextMp)?.account_id;
      return {
        ...prev,
        marketplace: nextMp,
        account_id: accountId || matchingAcc || prev.account_id,
      };
    });
  }, [marketplace, accountId, accounts]);

  const loadAdjustments = async () => {
    setLoading(true);
    setError("");
    try {
      const data = await request("/api/v1/adjustments", {
        query: {
          date_from: dateFrom,
          date_to: dateTo,
          marketplace: marketplace || "all",
          account_id: accountId || undefined,
          kind: kindFilter || undefined,
        },
      });
      setRows(Array.isArray(data) ? data : []);
    } catch (err) {
      setError(err.message || "Не удалось загрузить корректировки по SKU");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAdjustments();
  }, [dateFrom, dateTo, marketplace, accountId, kindFilter]);

  const availableAccounts = useMemo(
    () => accounts.filter((a) => a.marketplace === form.marketplace),
    [accounts, form.marketplace],
  );

  const summary = useMemo(() => {
    let extAd = 0;
    let buyoutQty = 0;
    let buyoutRev = 0;
    let buyoutExtra = 0;
    for (const r of rows) {
      if (r.kind === "external_ad") {
        extAd += Number(r.total_amount_rub || 0);
      } else if (r.kind === "self_buyout") {
        const q = Number(r.qty || 0);
        const unit = Number(r.unit_buyout_rub || 0);
        const extra = Number(r.extra_cost_rub || 0);
        buyoutQty += q;
        buyoutRev += q * unit;
        buyoutExtra += extra > 0 ? extra : Math.max(0, Number(r.total_amount_rub || 0) - q * unit);
      }
    }
    return { extAd, buyoutQty, buyoutRev, buyoutExtra };
  }, [rows]);

  const handleCreate = async (e) => {
    e.preventDefault();
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const isBuyout = form.kind === "self_buyout";
      const payload = {
        marketplace: form.marketplace,
        account_id: form.account_id.trim(),
        product_id: form.product_id.trim(),
        offer_id: form.offer_id.trim(),
        size: form.size.trim(),
        event_date: form.event_date,
        kind: form.kind,
        channel: form.channel.trim(),
        qty: isBuyout ? Number(form.qty || 1) : 0,
        unit_buyout_rub: isBuyout ? Number(form.unit_buyout_rub || 0) : 0,
        extra_cost_rub: isBuyout ? Number(form.extra_cost_rub || 0) : 0,
        total_amount_rub: isBuyout
          ? (form.total_amount_rub !== "" ? Number(form.total_amount_rub) : null)
          : Number(form.total_amount_rub || 0),
        comment: form.comment.trim(),
      };
      await request("/api/v1/adjustments", { method: "POST", body: payload });
      setNotice("Запись добавлена и учтена в экономике SKU и P&L");
      setForm((prev) => ({ ...prev, product_id: "", offer_id: "", total_amount_rub: "", comment: "" }));
      await loadAdjustments();
      onChanged?.();
    } catch (err) {
      setError(err.message || "Ошибка добавления корректировки");
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (id) => {
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await request(`/api/v1/adjustments/${id}`, { method: "DELETE" });
      setNotice("Запись удалена");
      await loadAdjustments();
      onChanged?.();
    } catch (err) {
      setError(err.message || "Ошибка удаления записи");
    } finally {
      setBusy(false);
    }
  };

  const handleFileImport = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || !canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const qs = new URLSearchParams();
      if (marketplace && marketplace !== "all") qs.set("marketplace", marketplace);
      if (accountId) qs.set("account_id", accountId);
      const url = new URL(
        `${getApiBase()}/api/v1/adjustments/import-file${qs.toString() ? `?${qs.toString()}` : ""}`,
        window.location.origin,
      );
      const fd = new FormData();
      fd.append("file", file);
      const headers = {};
      const key = getApiKey();
      const org = getSettings().organizationId;
      if (key) headers["X-API-Key"] = key;
      if (org) headers["X-Organization-Id"] = org;

      const resp = await fetch(url.toString(), {
        method: "POST",
        headers,
        body: fd,
        credentials: "omit",
      });
      if (!resp.ok) {
        const text = await resp.text();
        let msg = text;
        try {
          const parsed = JSON.parse(text);
          msg = parsed?.error?.message || parsed?.detail || text;
        } catch {
          // ignore
        }
        throw new Error(`HTTP ${resp.status}: ${msg}`);
      }
      const res = await resp.json();
      setNotice(`Импортировано строк: ${res.imported_count ?? 0}${res.errors?.length ? ` (предупреждений: ${res.errors.length})` : ""}`);
      await loadAdjustments();
      onChanged?.();
    } catch (err) {
      setError(err.message || "Ошибка импорта файла");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 tabular-nums">
        <MetricCard
          label="Внешняя реклама"
          value={nullableMoneyFmt(summary.extAd)}
          subvalue="Уменьшает чистую маржу SKU и учитывается в общем ДРР"
          accent="blue"
        />
        <MetricCard
          label="Самовыкупы, шт"
          value={nullableNumberFmt(summary.buyoutQty, 0)}
          subvalue="Количество выкупленных единиц по журналу"
        />
        <MetricCard
          label="Выручка самовыкупов"
          value={nullableMoneyFmt(summary.buyoutRev)}
          subvalue="Отделяется от органической выручки без двойного счёта"
          accent="warning"
        />
        <MetricCard
          label="Доп. расходы самовыкупов"
          value={nullableMoneyFmt(summary.buyoutExtra)}
          subvalue="Услуги/комиссии сверх стоимости товара"
          accent="error"
        />
      </section>

      <section className="md3-card-elevated p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {[
              ["", "Все типы"],
              ["external_ad", "Внешняя реклама"],
              ["self_buyout", "Самовыкупы"],
            ].map(([id, label]) => (
              <button
                key={id || "all"}
                type="button"
                onClick={() => setKindFilter(id)}
                aria-pressed={kindFilter === id}
                className={`px-3 py-1.5 rounded-full text-xs font-semibold border transition-colors active:scale-[0.96] ${
                  kindFilter === id
                    ? "bg-[var(--color-primary)] border-[var(--color-primary)] text-white"
                    : "border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          {canEdit && (
            <label className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] cursor-pointer active:scale-[0.96] transition-transform">
              <UploadSimple size={15} aria-hidden="true" />
              <span>Импорт CSV / XLSX</span>
              <input
                type="file"
                accept=".csv,.xlsx"
                disabled={busy}
                className="sr-only"
                onChange={handleFileImport}
              />
            </label>
          )}
        </div>

        {!canEdit && (
          <div className="flex items-center gap-2 rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] px-3 py-2 text-xs text-[var(--color-on-surface-variant)]">
            <ShieldCheck size={16} aria-hidden="true" />
            <span>Только просмотр: добавление и импорт корректировок доступны ролям Менеджер / Админ / Владелец.</span>
          </div>
        )}

        {notice && (
          <div role="status" className="rounded-xl border border-[var(--color-success)]/30 bg-[var(--color-success-container)]/50 px-3 py-2 text-xs text-[var(--color-success)]">
            {notice}
          </div>
        )}
        {error && (
          <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {error}
          </div>
        )}

        {canEdit && (
          <form onSubmit={handleCreate} className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-4 space-y-3">
            <div className="flex items-center gap-2 text-xs font-bold text-[var(--color-on-surface)]">
              {form.kind === "external_ad" ? <Megaphone size={15} /> : <ShoppingBag size={15} />}
              <span>Добавить запись вручную</span>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">Тип</span>
                <select
                  value={form.kind}
                  onChange={(e) => setForm((f) => ({ ...f, kind: e.target.value }))}
                  className={inputCls}
                >
                  <option value="external_ad">Внешняя реклама</option>
                  <option value="self_buyout">Самовыкуп</option>
                </select>
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">Дата</span>
                <input
                  type="date"
                  required
                  value={form.event_date}
                  onChange={(e) => setForm((f) => ({ ...f, event_date: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">Площадка</span>
                <select
                  value={form.marketplace}
                  onChange={(e) => {
                    const nextMp = e.target.value;
                    const firstAid = accounts.find((a) => a.marketplace === nextMp)?.account_id || "";
                    setForm((f) => ({ ...f, marketplace: nextMp, account_id: firstAid || f.account_id }));
                  }}
                  className={inputCls}
                >
                  <option value="wb">Wildberries</option>
                  <option value="ozon">Ozon</option>
                  <option value="ym">Яндекс Маркет</option>
                </select>
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">Кабинет</span>
                {availableAccounts.length > 0 ? (
                  <select
                    required
                    value={form.account_id}
                    onChange={(e) => setForm((f) => ({ ...f, account_id: e.target.value }))}
                    className={inputCls}
                  >
                    {availableAccounts.map((a) => (
                      <option key={a.account_id} value={a.account_id}>{a.title || a.account_id}</option>
                    ))}
                  </select>
                ) : (
                  <input
                    type="text"
                    required
                    value={form.account_id}
                    onChange={(e) => setForm((f) => ({ ...f, account_id: e.target.value }))}
                    className={inputCls}
                  />
                )}
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">Артикул площадки</span>
                <input
                  type="text"
                  required
                  placeholder="ID товара"
                  value={form.product_id}
                  onChange={(e) => setForm((f) => ({ ...f, product_id: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">Артикул продавца</span>
                <input
                  type="text"
                  placeholder="Опционально"
                  value={form.offer_id}
                  onChange={(e) => setForm((f) => ({ ...f, offer_id: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">Канал / источник</span>
                <input
                  type="text"
                  placeholder={form.kind === "external_ad" ? "Telegram / VK / Блогер" : "Сервис / группа"}
                  value={form.channel}
                  onChange={(e) => setForm((f) => ({ ...f, channel: e.target.value }))}
                  className={inputCls}
                />
              </label>

              {form.kind === "self_buyout" ? (
                <>
                  <label className="space-y-1 text-xs">
                    <span className="font-semibold text-[var(--color-on-surface-variant)]">Кол-во, шт</span>
                    <input
                      type="number"
                      min="1"
                      required
                      value={form.qty}
                      onChange={(e) => setForm((f) => ({ ...f, qty: e.target.value }))}
                      className={inputCls}
                    />
                  </label>
                  <label className="space-y-1 text-xs">
                    <span className="font-semibold text-[var(--color-on-surface-variant)]">Цена выкупа, ₽</span>
                    <input
                      type="number"
                      min="0"
                      step="0.01"
                      required
                      value={form.unit_buyout_rub}
                      onChange={(e) => setForm((f) => ({ ...f, unit_buyout_rub: e.target.value }))}
                      className={inputCls}
                    />
                  </label>
                  <label className="space-y-1 text-xs">
                    <span className="font-semibold text-[var(--color-on-surface-variant)]">Доп. расход, ₽</span>
                    <input
                      type="number"
                      min="0"
                      step="0.01"
                      value={form.extra_cost_rub}
                      onChange={(e) => setForm((f) => ({ ...f, extra_cost_rub: e.target.value }))}
                      className={inputCls}
                    />
                  </label>
                </>
              ) : (
                <label className="space-y-1 text-xs">
                  <span className="font-semibold text-[var(--color-on-surface-variant)]">Сумма расхода, ₽</span>
                  <input
                    type="number"
                    min="0"
                    step="0.01"
                    required
                    value={form.total_amount_rub}
                    onChange={(e) => setForm((f) => ({ ...f, total_amount_rub: e.target.value }))}
                    className={inputCls}
                  />
                </label>
              )}

              <label className="space-y-1 text-xs sm:col-span-2">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">Комментарий</span>
                <input
                  type="text"
                  placeholder="Примечание к расходу или выкупу"
                  value={form.comment}
                  onChange={(e) => setForm((f) => ({ ...f, comment: e.target.value }))}
                  className={inputCls}
                />
              </label>
            </div>

            <div className="flex justify-end">
              <button
                type="submit"
                disabled={busy}
                className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--color-primary)] px-4 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform"
              >
                <Plus size={14} aria-hidden="true" />
                Добавить запись
              </button>
            </div>
          </form>
        )}
      </section>

      {loading ? (
        <Spinner />
      ) : !rows.length ? (
        <EmptyState message="Нет записей внешней рекламы и самовыкупов за выбранный период" />
      ) : (
        <DataTable
          rows={rows}
          exportName={`Корректировки SKU ${dateFrom}_${dateTo}`}
          stateKey="rnp-adjustments"
          rowKey={(r) => r.adjustment_id}
          minWidth={980}
          columns={[
            {
              key: "event_date",
              label: "Дата",
              type: "date",
              render: (r) => <span className="font-mono text-xs">{ruDate(r.event_date)}</span>,
            },
            {
              key: "kind",
              label: "Тип",
              type: "text",
              value: (r) => (KIND_META[r.kind] || {}).label || r.kind,
              render: (r) => {
                const km = KIND_META[r.kind] || { label: r.kind, variant: "default" };
                return <Badge variant={km.variant}>{km.label}</Badge>;
              },
            },
            {
              key: "marketplace",
              label: "Площадка",
              type: "text",
              value: (r) => marketplaceName(r.marketplace),
            },
            { key: "account_id", label: "Кабинет", type: "text" },
            {
              key: "product_id",
              label: "Артикул площадки",
              type: "text",
              render: (r) => <span className="font-mono text-xs">{r.product_id}</span>,
            },
            { key: "offer_id", label: "Артикул продавца", type: "text" },
            { key: "channel", label: "Канал", type: "text" },
            {
              key: "qty",
              label: "Кол-во",
              type: "number",
              render: (r) => <span className="font-mono">{r.kind === "self_buyout" ? nullableNumberFmt(r.qty, 0) : "—"}</span>,
            },
            {
              key: "unit_buyout_rub",
              label: "Цена выкупа",
              type: "money",
              render: (r) => <span className="font-mono">{r.kind === "self_buyout" ? nullableMoneyFmt(r.unit_buyout_rub) : "—"}</span>,
            },
            {
              key: "extra_cost_rub",
              label: "Доп. расход",
              type: "money",
              render: (r) => <span className="font-mono">{r.kind === "self_buyout" ? nullableMoneyFmt(r.extra_cost_rub) : "—"}</span>,
            },
            {
              key: "total_amount_rub",
              label: "Сумма, ₽",
              type: "money",
              render: (r) => <span className="font-mono font-semibold">{nullableMoneyFmt(r.total_amount_rub)}</span>,
            },
            { key: "comment", label: "Комментарий", type: "text" },
            ...(canEdit
              ? [
                  {
                    key: "actions",
                    label: "",
                    exportable: false,
                    render: (r) => (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => handleDelete(r.adjustment_id)}
                        aria-label={`Удалить корректировку ${r.adjustment_id}`}
                        className="p-1.5 rounded-lg text-[var(--color-error)] hover:bg-[var(--color-error-container)]/50 active:scale-[0.96] transition-transform"
                      >
                        <Trash size={14} />
                      </button>
                    ),
                  },
                ]
              : []),
          ]}
        />
      )}
    </div>
  );
}
