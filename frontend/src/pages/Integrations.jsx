import { useSearchParams } from "react-router-dom";
import { useState, useEffect } from "react";
import { useI18n } from "../utils/i18n.jsx";
import { request } from "../utils/api.js";
import { Spinner } from "../components/StatusChip.jsx";
import SyncPanel from "../components/SyncPanel.jsx";
import BormoSkladBridgeCard from "../components/BormoSkladBridgeCard.jsx";
import { Plus, Trash, PaperPlaneRight, Check, XCircle, ArrowsClockwise, Lightning, Copy } from "@phosphor-icons/react";

const DELIVERY_STYLES = {
  delivered: "border-green-500",
  retrying: "border-amber-500",
  dead_letter: "border-red-500",
  blocked: "border-red-500",
  skipped: "border-gray-400",
};

export default function Integrations() {
  const { t } = useI18n();
  const [searchParams] = useSearchParams();
  const marketplace = searchParams.get("marketplace") || "";
  const accountId = searchParams.get("accountId") || "";
  const [tab, setTab] = useState(searchParams.get("tab") || "sync");
  const [subs, setSubs] = useState([]);
  const [logs, setLogs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [skuInput, setSkuInput] = useState("");
  const [stockInput, setStockInput] = useState("");
  const [warehouseInput, setWarehouseInput] = useState("");
  const [pushResults, setPushResults] = useState(null);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState({ name: "", endpoint_url: "", events: [] });
  const [eventTypes, setEventTypes] = useState([]);
  const [revealedSecret, setRevealedSecret] = useState(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [stockConfig, setStockConfig] = useState(null);

  useEffect(() => {
    setLoading(true);
    Promise.all([
      request("/api/v1/integrations/subscriptions").then(r => r || []).catch(() => []),
      request("/api/v1/integrations/logs").then(r => r || []).catch(() => []),
      request("/api/v1/integrations/events").then(r => r || []).catch(() => []),
      request("/api/v1/integrations/stock/config").catch(() => null),
    ]).then(([s, l, e, stock]) => {
      setSubs(s);
      setLogs(l);
      setEventTypes(e);
      setStockConfig(stock);
      setLoading(false);
    });
  }, []);

  const run = async (fn) => {
    setError("");
    setNotice("");
    try {
      return await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      return null;
    }
  };

  const toggleEvent = (eventType) => {
    setForm((f) => ({
      ...f,
      events: f.events.includes(eventType)
        ? f.events.filter((e) => e !== eventType)
        : [...f.events, eventType],
    }));
  };

  const handlePushStock = async () => {
    const items = skuInput.split("\n").filter(Boolean).map((line) => {
      const parts = line.split(",");
      return {
        sku: parts[0].trim(),
        stock: Number((parts[1] ?? "").trim() || stockInput || "0"),
        warehouse_id: marketplace === "ym" && stockConfig?.ym_stock_mode !== "partner" ? null : (parseInt(parts[2] || warehouseInput || "0", 10) || null),
      };
    });
    if (items.length === 0) return;
    const params = { marketplace };
    if (accountId) params.account_id = accountId;
    const results = await run(() => request("/api/v1/integrations/stock/update", {
      method: "POST",
      body: items,
      query: params,
      admin: true,
    }));
    setPushResults(results);
  };

  const handleAddSub = async () => {
    const created = await run(() => request("/api/v1/integrations/subscriptions", {
      method: "POST",
      body: { name: form.name, endpoint_url: form.endpoint_url, events: form.events },
      admin: true,
    }));
    if (created) {
      const { secret, ...sub } = created;
      setSubs((prev) => [sub, ...prev]);
      setRevealedSecret({ name: sub.name, secret });
      setShowForm(false);
      setForm({ name: "", endpoint_url: "", events: [] });
    }
  };

  const handleRotate = async (sub) => {
    const rotated = await run(() => request(`/api/v1/integrations/subscriptions/${sub.subscription_id}/rotate-secret`, {
      method: "POST",
      admin: true,
    }));
    if (rotated) setRevealedSecret({ name: sub.name, secret: rotated.secret });
  };

  const handleTest = async (sub) => {
    const result = await run(() => request(`/api/v1/integrations/subscriptions/${sub.subscription_id}/test`, {
      method: "POST",
      admin: true,
    }));
    if (result) setNotice(`Тестовое событие ${result.event_id} поставлено в очередь`);
  };

  const handleDeleteSub = async (id) => {
    const ok = await run(() => request(`/api/v1/integrations/subscriptions/${id}`, {
      method: "DELETE",
      admin: true,
    }));
    if (ok) setSubs((prev) => prev.filter((s) => s.subscription_id !== id));
  };

  if (loading) return <Spinner />;

  return (
    <div className="space-y-4">
      {error && (
        <div role="alert" className="md3-card-elevated p-3 border-l-4 border-red-500 text-sm text-red-700">{error}</div>
      )}
      {notice && (
        <div role="status" className="md3-card-elevated p-3 border-l-4 border-green-500 text-sm">{notice}</div>
      )}
      <BormoSkladBridgeCard />
      {revealedSecret && (
        <div role="alert" className="md3-card-elevated p-3 border-l-4 border-amber-500 space-y-2">
          <p className="text-sm font-semibold">
            Секрет подписи для «{revealedSecret.name}» — показывается один раз. Сохраните его у получателя.
          </p>
          <div data-tour="secret" className="flex items-center gap-2">
            <code className="text-xs break-all bg-[var(--color-surface-container)] px-2 py-1 rounded">{revealedSecret.secret}</code>
            <button
              type="button"
              aria-label="Скопировать секрет"
              onClick={() => navigator.clipboard?.writeText(revealedSecret.secret)}
              className="p-1.5 rounded-full hover:bg-[var(--color-surface-container)]"
            >
              <Copy size={14} />
            </button>
          </div>
          <button type="button" onClick={() => setRevealedSecret(null)} className="text-xs underline">Я сохранил секрет</button>
        </div>
      )}
      <div data-tour="tabs" className="flex gap-2 border-b border-[var(--color-outline-variant)] pb-2">
        {["sync", "stock", "webhooks", "logs"].map((tKey) => (
          <button
            key={tKey}
            onClick={() => setTab(tKey)}
            className={`px-4 py-1.5 rounded-full text-sm font-medium transition-colors ${
              tab === tKey
                ? "bg-[var(--color-primary)] text-white"
                : "text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
            }`}
          >
            {tKey === "sync" ? "Синхронизация данных" : tKey === "stock" ? "Загрузка остатков" : tKey === "webhooks" ? "Webhook подписки" : "Логи"}
          </button>
        ))}
      </div>

      {tab === "sync" && <SyncPanel />}
      {tab === "stock" && (
        <div className="space-y-4">
          <div className="md3-card-elevated p-4 space-y-3">
            <h3 data-tour="stocks" className="text-sm font-semibold text-[var(--color-on-surface)]">
              Отправить остатки на маркетплейсы
            </h3>
            {marketplace === "ym" && (() => {
              const ymAccounts = stockConfig?.ym_accounts || [];
              const selectedYm = ymAccounts.find((a) => a.account_id === accountId);
              if (selectedYm && !selectedYm.stock_push_supported) {
                return (
                  <p role="alert" className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                    Выбрана кампания FBY ({selectedYm.campaign_id}): остатки FBY управляются складами Яндекс Маркета. Выберите кампанию FBS/DBS/Express в переключателе кабинетов.
                  </p>
                );
              }
              if (ymAccounts.length > 1 && !accountId) {
                return (
                  <p className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                    Подключено несколько кампаний Яндекс Маркета ({ymAccounts.map((a) => `${a.placement_type || "YM"} ${a.campaign_id}`).join(", ")}). Выберите нужный магазин (FBS/DBS/Express) в переключателе кабинетов вверху.
                  </p>
                );
              }
              return null;
            })()}
            {(marketplace === "wb" || marketplace === "ozon") && (() => {
              const allWarehouses =
                marketplace === "wb"
                  ? stockConfig?.wb_warehouses || []
                  : stockConfig?.ozon_warehouses || [];
              const scopedWarehouses = accountId
                ? allWarehouses.filter((w) => w.account_id === accountId)
                : allWarehouses;
              if (stockConfig && scopedWarehouses.length === 0) {
                return (
                  <p role="alert" className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                    Склады продавца {marketplace === "wb" ? "WB" : "Ozon"} не синхронизированы. Сначала выполните синхронизацию остатков; загрузка остатков на склады маркетплейса ({marketplace === "wb" ? "FBW" : "FBO"}) заблокирована.
                  </p>
                );
              }
              if (scopedWarehouses.length === 0) return null;
              return (
                <div className="space-y-1.5">
                  <p className="text-xs font-medium text-[var(--color-on-surface-variant)]">
                    Доступные склады продавца ({marketplace === "wb" ? "WB" : "Ozon"}):
                  </p>
                  <div className="flex flex-wrap gap-1.5">
                    {scopedWarehouses.map((w) => {
                      const modelLabel = w.fulfillment_model === "RFBS" ? "rFBS" : (w.fulfillment_model || "FBS");
                      const selected = warehouseInput === String(w.warehouse_id);
                      return (
                        <button
                          key={`${w.account_id}:${w.warehouse_id}`}
                          type="button"
                          disabled={!w.stock_push_supported}
                          onClick={() => setWarehouseInput(String(w.warehouse_id))}
                          className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs border transition-colors active:scale-[0.96] disabled:opacity-50 ${
                            selected
                              ? "bg-[var(--color-primary-container)] text-[var(--color-on-primary-container)] border-[var(--color-primary)]"
                              : "bg-[var(--color-surface)] text-[var(--color-on-surface)] border-[var(--color-outline-variant)] hover:bg-[var(--color-surface-container)]"
                          }`}
                        >
                          <span className="font-mono">{w.warehouse_id}</span>
                          <span>{w.name || "—"}</span>
                          <span className="px-1.5 py-0.2 rounded-full text-[10px] font-semibold bg-emerald-500/15 text-emerald-700">
                            {modelLabel}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })()}
            <p className="text-xs text-[var(--color-on-surface-variant)]">
              Формат: <code>sku, количество</code>{marketplace === "ym" ? (stockConfig?.ym_stock_mode === "partner" ? ", partner warehouse id" : "; адресат: настроенная кампания и группа складов") : ", warehouse_id"}
            </p>
            <textarea data-tour="rows"
              className="w-full px-3 py-2 rounded-lg border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm min-h-[100px] font-mono"
              value={skuInput}
              onChange={(e) => setSkuInput(e.target.value)}
              placeholder={marketplace === "ym" && stockConfig?.ym_stock_mode !== "partner" ? "article-01, 50&#10;article-02, 25" : "article-01, 50, 7543&#10;article-02, 25, 7543"}
            />
            {(marketplace !== "ym" || stockConfig?.ym_stock_mode === "partner") && <div className="flex gap-2 items-center">
              <input data-tour="quantity"
                className="w-32 px-2 py-1 rounded border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm"
                value={stockInput}
                onChange={(e) => setStockInput(e.target.value)}
                placeholder="0 (обнулить)"
              />
              <input data-tour="warehouse"
                className="w-32 px-2 py-1 rounded border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm"
                value={warehouseInput}
                onChange={(e) => setWarehouseInput(e.target.value)}
                placeholder={marketplace === "ym" ? "ID склада Я.Маркета" : marketplace === "ozon" ? "ID склада Ozon" : "ID склада WB"}
              />
            </div>}
            <div>
              <button data-tour="send"
                onClick={handlePushStock}
                className="flex items-center gap-1 px-4 py-1.5 rounded-full bg-[var(--color-primary)] text-white text-sm font-medium"
              >
                <PaperPlaneRight size={14} /> Отправить
              </button>
            </div>
          </div>

          {pushResults && (
            <div className="space-y-2">
              {pushResults.map((r, i) => (
                <div
                  key={i}
                  className={`md3-card-elevated p-3 flex items-center gap-2 ${
                    r.success ? "border-l-4 border-green-500" : "border-l-4 border-red-500"
                  }`}
                >
                  {r.success ? (
                    <Check size={18} className="text-green-600" />
                  ) : (
                    <XCircle size={18} className="text-red-600" />
                  )}
                  <div>
                    <span className="text-sm font-medium">{r.marketplace.toUpperCase()}</span>
                    {!r.success && r.errors.length > 0 && (
                      <p className="text-xs text-red-600">{r.errors.join("; ")}</p>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {tab === "webhooks" && (
        <div className="space-y-3">
          <div className="flex justify-between items-center">
            <span className="text-sm font-semibold text-[var(--color-on-surface)]">
              Webhook подписки
            </span>
            <button data-tour="subscription"
              onClick={() => setShowForm(!showForm)}
              className="flex items-center gap-1 px-3 py-1 rounded-full bg-[var(--color-primary)] text-white text-sm font-medium"
            >
              <Plus size={14} /> Добавить
            </button>
          </div>

          {showForm && (
            <div data-tour="endpoint" className="md3-card-elevated p-3 space-y-2">
              <input
                className="w-full px-2 py-1 rounded border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm"
                value={form.name}
                onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
                placeholder="Название"
              />
              <input
                className="w-full px-2 py-1 rounded border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm"
                value={form.endpoint_url}
                onChange={(e) => setForm((f) => ({ ...f, endpoint_url: e.target.value }))}
                placeholder="https://..."
              />
              <fieldset className="flex flex-wrap gap-3">
                <legend className="text-xs text-[var(--color-on-surface-variant)] mb-1">События</legend>
                {eventTypes.map((eventType) => (
                  <label key={eventType} className="flex items-center gap-1 text-xs">
                    <input
                      type="checkbox"
                      checked={form.events.includes(eventType)}
                      onChange={() => toggleEvent(eventType)}
                    />
                    <span className="font-mono">{eventType}</span>
                  </label>
                ))}
              </fieldset>
              <p className="text-xs text-[var(--color-on-surface-variant)]">
                Только HTTPS-адреса в интернете. Секрет подписи будет сгенерирован и показан один раз.
              </p>
              <button
                onClick={handleAddSub}
                disabled={!form.name || !form.endpoint_url || form.events.length === 0}
                className="px-3 py-1 rounded-full bg-[var(--color-primary)] text-white text-sm font-medium"
              >
                <Check size={14} className="inline mr-1" /> Сохранить
              </button>
            </div>
          )}

          {subs.length === 0 ? (
            <p className="text-sm text-[var(--color-on-surface-variant)] py-8 text-center">
              Нет подписок
            </p>
          ) : (
            subs.map((sub) => (
              <div key={sub.subscription_id} className="md3-card-elevated p-3 flex items-start justify-between">
                <div>
                  <p className="text-sm font-medium text-[var(--color-on-surface)]">{sub.name}</p>
                  <p className="text-xs text-[var(--color-on-surface-variant)] font-mono">{sub.endpoint_url}</p>
                  {sub.events?.length > 0 && (
                    <div className="flex gap-1 mt-1">
                      {sub.events.map((ev) => (
                        <span key={ev} className="text-xs px-1.5 py-0.5 rounded bg-[var(--color-surface-container)]">{ev}</span>
                      ))}
                    </div>
                  )}
                </div>
                <div data-tour="manage" className="flex gap-1">
                  <button
                    onClick={() => handleTest(sub)}
                    aria-label="Отправить тестовое событие"
                    title="Отправить тестовое событие"
                    className="p-1.5 rounded-full hover:bg-[var(--color-surface-container)]"
                  >
                    <Lightning size={14} />
                  </button>
                  <button
                    onClick={() => handleRotate(sub)}
                    aria-label="Сменить секрет"
                    title="Сменить секрет"
                    className="p-1.5 rounded-full hover:bg-[var(--color-surface-container)]"
                  >
                    <ArrowsClockwise size={14} />
                  </button>
                  <button
                    onClick={() => handleDeleteSub(sub.subscription_id)}
                    aria-label="Удалить подписку"
                    title="Удалить подписку"
                    className="p-1.5 rounded-full hover:bg-[var(--color-surface-container)] text-red-500"
                  >
                    <Trash size={14} />
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      )}

      {tab === "logs" && (
        <div data-tour="logs" className="space-y-2">
          {logs.length === 0 ? (
            <p className="text-sm text-[var(--color-on-surface-variant)] py-8 text-center">Нет логов</p>
          ) : (
            logs.map((log) => (
              <div
                key={log.log_id}
                className={`md3-card-elevated p-3 border-l-4 ${
                  DELIVERY_STYLES[log.status] || (log.success ? "border-green-500" : "border-red-500")
                }`}
              >
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-xs font-mono text-[var(--color-on-surface-variant)]">{log.event_type}</span>
                  <span className={`text-xs font-semibold ${log.success ? "text-green-600" : "text-red-600"}`}>
                    {log.status || (log.success ? "OK" : "failed")}
                    {log.response_status ? ` · HTTP ${log.response_status}` : ""}
                  </span>
                  <span className="text-xs text-[var(--color-on-surface-variant)]">попытка {log.attempt}</span>
                  {log.next_retry_at && (
                    <span className="text-xs text-[var(--color-on-surface-variant)]">повтор: {new Date(log.next_retry_at).toLocaleString()}</span>
                  )}
                </div>
                {log.request_body && (
                  <p className="text-xs text-[var(--color-on-surface-variant)] mt-1 truncate">{log.request_body}</p>
                )}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}
