import { moscowTime, ozonProgress } from "../utils/ozonSync.mjs";
import { useCallback, useEffect, useRef, useState } from "react";
import { localTime, quotaView } from "../utils/syncQuota.mjs";
import { useSearchParams } from "react-router-dom";
import { request, safeCall } from "../utils/api.js";
import { isoDay } from "../utils/formats.js";
import { ArrowsClockwise, CheckCircle, Warning, Clock } from "@phosphor-icons/react";

const MARKETPLACE_TABS = [
  { id: "ym", label: "Яндекс Маркет" },
  { id: "wb", label: "Wildberries" },
  { id: "ozon", label: "Ozon" },
];

const STATUS_BADGE = {
  no_data: "bg-slate-100 text-slate-700",
  warning: "bg-amber-100 text-amber-900",
  completed: "bg-green-100 text-green-800",
  partial: "bg-amber-100 text-amber-900",
  rate_limited: "bg-amber-100 text-amber-900",
  waiting_quota: "bg-amber-100 text-amber-900",
  waiting_report: "bg-blue-100 text-blue-800",
  queued: "bg-blue-100 text-blue-800",
  running: "bg-blue-100 text-blue-800",
  failed: "bg-red-100 text-red-800",
  not_run: "bg-slate-100 text-slate-700",
};

export default function SyncPanel() {
  const [searchParams] = useSearchParams();
  const initialMp = searchParams.get("marketplace");
  const accountId = searchParams.get("accountId") || "";
  const [marketplace, setMarketplace] = useState(
    ["ym", "wb", "ozon"].includes(initialMp) ? initialMp : "ym"
  );
  const [statusData, setStatusData] = useState(null);
  const [settingsList, setSettingsList] = useState([]);
  const [dateFrom, setDateFrom] = useState(isoDay(-30));
  const [dateTo, setDateTo] = useState(isoDay(0));
  const [selected, setSelected] = useState([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const isOzon = marketplace === "ozon";
  const [statusUnavailable, setStatusUnavailable] = useState(false);
  const isYm = marketplace === "ym";
  const scope = JSON.stringify([marketplace, accountId]);
  const active = useRef(null);
  const [snapshot, setSnapshot] = useState(null);
  const [elapsed, setElapsed] = useState(0);
  const quotas = snapshot?.scope === scope ? snapshot.quotas : null;

  const loadStatus = useCallback(async () => {
    const session = active.current;
    if (session?.scope !== scope) return;
    const id = ++session.requestId;
    const acctQuery = accountId ? `&account_id=${encodeURIComponent(accountId)}` : "";
    const res = await safeCall(() => request(`/api/v1/sync/status?marketplace=${encodeURIComponent(marketplace)}${acctQuery}`));
    if (active.current !== session || id !== session.requestId) return;
    setStatusUnavailable(!res.ok);
    if (!res.ok) {
      setSnapshot(null);
      return;
    }
    const datasets = res.data?.datasets || [];
    setStatusData(res.data);
    if (!session.initialized) {
      setSelected(datasets.filter(d => !d.status_only).map(d => d.dataset));
      session.initialized = true;
    }
    if (isYm) {
      setElapsed(0);
      setSnapshot({ scope, at: performance.now(), quotas: new Map(datasets.map(d => [d.dataset, d.quota])) });
    }
  }, [scope, marketplace, accountId, isYm]);

  useEffect(() => {
    const session = { scope, requestId: 0 };
    active.current = session;
    setSnapshot(null);
    setStatusData(null);
    setStatusUnavailable(false);
    setSettingsList([]);
    setSelected([]);
    setBusy(false);
    setError("");
    setNotice("");
    loadStatus();
    safeCall(() => request(`/api/v1/sync/settings?marketplace=${encodeURIComponent(marketplace)}`))
      .then(res => {
        if (active.current === session && res.ok) setSettingsList(res.data?.items || []);
      });
    const refreshVisible = () => { if (!document.hidden) loadStatus(); };
    if (isYm || isOzon) window.addEventListener("online", loadStatus);
    if (isOzon) document.addEventListener("visibilitychange", refreshVisible);
    const refresh = (isYm || isOzon) && setInterval(refreshVisible, 30000);
    return () => {
      if (refresh) clearInterval(refresh);
      active.current = null;
      if (isOzon) document.removeEventListener("visibilitychange", refreshVisible);
      if (isYm || isOzon) window.removeEventListener("online", loadStatus);
    };
  }, [scope, marketplace, loadStatus, isYm, isOzon]);

  useEffect(() => {
    if (!quotas) return;
    const waits = [...quotas.values()].map(q => Date.parse(q?.next_allowed_at) - Date.parse(q?.server_now));
    const first = Math.min(...waits.filter(ms => ms > 0));
    if (!Number.isFinite(first)) return;
    const tick = setInterval(() => {
      const ms = performance.now() - snapshot.at;
      setElapsed(ms);
      if (ms >= first) {
        clearInterval(tick);
        setSnapshot(null);
        loadStatus();
      }
    }, 1000);
    return () => clearInterval(tick);
  }, [snapshot, quotas, loadStatus]);

  const toggleDataset = (ds) => {
    setSelected((old) => (old.includes(ds) ? old.filter((k) => k !== ds) : [...old, ds]));
  };

  const applyPreset = (days) => {
    setDateFrom(isoDay(-days));
    setDateTo(isoDay(0));
  };

  const handleRun = async () => {
    const session = active.current;
    setBusy(true);
    setError("");
    setNotice("");
    const res = await safeCall(() =>
      request("/api/v1/sync/run", {
        method: "POST",
        body: {
          marketplace,
          ...(accountId ? { account_id: accountId } : {}),
          datasets: selected,
          date_from: dateFrom,
          date_to: dateTo,
        },
      })
    );
    if (active.current !== session) return;
    setBusy(false);
    if (!res.ok) {
      setError(`Не удалось запустить синхронизацию: ${res.error}`);
      return;
    }
    const runs = res.data?.runs || [];
    if (isYm) {
      const failed = runs.find(r => r.status !== "queued");
      if (failed || !runs.length) {
        setError(failed?.error_message || failed?.message || "Сервер не подтвердил постановку в очередь.");
      } else {
        const next = Math.min(...runs.map(r => Date.parse(r.next_retry_at)).filter(Number.isFinite));
        setNotice(Number.isFinite(next) ? `В очереди · ближайшая попытка в ${localTime(next)}` : "В очереди");
      }
      loadStatus();
      return;
    }
    const dedupCount = runs.filter((r) => r.deduplicated).length;
    setNotice(
      `Запущено задач: ${runs.length - dedupCount}` +
        (dedupCount ? `, уже в очереди (без дублей): ${dedupCount}` : "") +
        ". После загрузки витрины пересчитаются автоматически."
    );
    loadStatus();
  };

  const handleSaveSettings = async () => {
    const session = active.current;
    setError("");
    setNotice("");
    const res = await safeCall(() =>
      request("/api/v1/sync/settings", {
        method: "PUT",
        body: { marketplace, items: settingsList },
      })
    );
    if (active.current !== session) return;
    if (!res.ok) {
      setError(`Не удалось сохранить настройки расписания: ${res.error}`);
      return;
    }
    setSettingsList(res.data?.items || settingsList);
    setNotice("Настройки автоматического цикла синхронизации сохранены.");
  };

  const updateSetting = (dataset, patch) => {
    setSettingsList((old) =>
      old.map((item) => (item.dataset === dataset ? { ...item, ...patch } : item))
    );
  };

  return (
    <section className="md3-card-elevated p-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-base font-semibold">
            Синхронизация данных ({MARKETPLACE_TABS.find((m) => m.id === marketplace)?.label || "Маркетплейс"})
          </h3>
          <p className="text-xs text-[var(--color-on-surface-variant)]">
            Ручная загрузка с выбором периода, статусы по наборам данных и настройки автоматического цикла.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div data-tour="syncMarket" className="inline-flex rounded-lg border border-[var(--color-outline-variant)] p-0.5 bg-slate-50">
            {MARKETPLACE_TABS.map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setMarketplace(tab.id)}
                className={`px-3 py-1 rounded-md text-xs font-medium transition ${
                  marketplace === tab.id
                    ? "bg-[var(--color-primary)] text-white"
                    : "text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
          {statusData && !(isOzon && statusUnavailable) && (
            <span
              className={`px-3 py-1 rounded-full text-xs font-semibold inline-flex items-center gap-1.5 ${
                statusData.overall_status === "complete"
                  ? "bg-green-100 text-green-800"
                  : "bg-amber-100 text-amber-900"
              }`}
            >
              {statusData.overall_status === "complete" ? <CheckCircle size={14} /> : <Warning size={14} />}
              {statusData.overall_label}
            </span>
          )}
        </div>
      </div>

      {isOzon && statusUnavailable && (
        <p role="alert" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
          Статус Ozon недоступен. Данные на экране могут быть устаревшими. Повторим проверку через 30 секунд.
        </p>
      )}
      {error && <p role="alert" className="rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-800">{error}</p>}
      {notice && <p className="rounded-lg bg-blue-50 border border-blue-200 p-3 text-sm text-blue-900">{notice}</p>}
      {statusData && statusData.overall_status === "partial" && (statusData.incomplete_datasets?.length > 0 || statusData.datasets?.some((d) => d.error_message)) && (
        <div role="status" className="rounded-lg bg-amber-50 border border-amber-300 p-3 text-xs text-amber-950 space-y-1">
          <p className="font-semibold">
            Не все наборы данных обновлены полностью
            {statusData.incomplete_datasets?.length ? `: ${statusData.incomplete_datasets.join(", ")}` : "."}
          </p>
          {(statusData.datasets || [])
            .filter((d) => d.error_message)
            .map((d) => (
              <p key={d.dataset}>
                <span className="font-medium">{d.label}:</span> {d.error_message}
              </p>
            ))}
        </div>
      )}

      <div className="rounded-xl border border-[var(--color-outline-variant)] p-3 space-y-3">
        <div data-tour="syncPeriod" className="flex flex-wrap items-end gap-3">
          <label className="text-xs">
            <span className="block mb-1 font-medium">Дата с</span>
            <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} className="rounded-lg border px-2 py-1.5 text-sm" />
          </label>
          <label className="text-xs">
            <span className="block mb-1 font-medium">Дата по</span>
            <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} className="rounded-lg border px-2 py-1.5 text-sm" />
          </label>
          <div className="flex gap-1.5">
            {[7, 30, 90].map((d) => (
              <button key={d} type="button" onClick={() => applyPreset(d)} className="rounded-lg border px-2.5 py-1.5 text-xs hover:bg-slate-50">
                {d} дн.
              </button>
            ))}
          </div>
          <button data-tour="startSync"
            type="button"
            disabled={busy || selected.length === 0}
            onClick={handleRun}
            className="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-[var(--color-primary)] text-white px-4 py-2 text-sm font-medium disabled:opacity-50"
          >
            <ArrowsClockwise size={16} />
            Загрузить данные сейчас
          </button>
        </div>

        <div data-tour="datasets" className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2 text-xs">
          {(statusData?.datasets || []).filter(ds => !ds.status_only).map((ds) => (
            <label key={ds.dataset} className="flex items-center gap-2 p-2 rounded-lg border border-slate-200">
              <input
                type="checkbox"
                checked={selected.includes(ds.dataset)}
                onChange={() => toggleDataset(ds.dataset)}
              />
              <span>{ds.label}</span>
            </label>
          ))}
        </div>
        <p className="text-xs text-[var(--color-on-surface-variant)]">
          Будут загружены выбранные наборы (каталог, цены, остатки, заказы/продажи, финансовые отчёты, реклама, воронка) с последующим пересчётом витрин.
        </p>
      </div>

      {statusData?.datasets && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead data-tour="syncStatus">
              <tr className="border-b border-[var(--color-outline-variant)] text-left text-[var(--color-on-surface-variant)]">
                <th className="py-2 pr-3">Набор данных</th>
                <th className="py-2 pr-3">Статус</th>
                <th className="py-2 pr-3">Загружено строк</th>
                <th className="py-2 pr-3">Последний успех</th>
                <th className="py-2 pr-3">Повтор / Причина</th>
                <th className="py-2">{isOzon ? "Время загрузки" : "Run ID"}</th>
              </tr>
            </thead>
            <tbody>
              {statusData.datasets.map((ds) => (
                <tr key={ds.dataset} className="border-b border-slate-100">
                  <td className="py-2 pr-3 font-medium">{ds.label}</td>
                  <td className="py-2 pr-3">
                    <span className={`px-2 py-0.5 rounded-full font-semibold ${STATUS_BADGE[ds.notice_kind || ds.status] || STATUS_BADGE.not_run}`}>
                      {ds.status_label}
                    </span>
                    {isOzon && <div className="mt-1 tabular-nums">{ozonProgress(ds)}</div>}
                    {Array.isArray(ds.accounts) && ds.accounts.length > 1 && (
                      <div className="mt-1 flex flex-wrap gap-1">
                        {ds.accounts.map((acc) => (
                          <span
                            key={acc.account_id}
                            className={`px-1.5 py-0.5 rounded text-[10px] font-medium tabular-nums ${STATUS_BADGE[acc.notice_kind || acc.status] || STATUS_BADGE.not_run}`}
                            title={acc.error_message || acc.notice_message || acc.status_label}
                          >
                            {acc.account_id}: {acc.status_label}
                          </span>
                        ))}
                      </div>
                    )}
                  </td>
                  <td className="py-2 pr-3 font-mono">{ds.rows_ingested ?? (isOzon ? "—" : 0)}</td>
                  <td className="py-2 pr-3 font-mono">{isOzon ? moscowTime(ds.last_success_at) : ds.last_success_at ? String(ds.last_success_at).slice(0, 16) : "—"}</td>
                  <td className="py-2 pr-3">
                    {isOzon && ds.reason_label && <div>{ds.reason_label}</div>}
                    {isOzon && ds.next_attempt_at && <span className="text-amber-800">Следующая попытка · {moscowTime(ds.next_attempt_at)}</span>}
                    {!isOzon && ds.next_retry_at && (
                      <span className="inline-flex items-center gap-1 text-amber-800 mr-2">
                        <Clock size={12} /> Повтор: {String(ds.next_retry_at).slice(0, 16)}
                      </span>
                    )}
                    {ds.notice_message && (
                      <span className={ds.notice_kind === "warning" ? "text-amber-800" : "text-slate-600"}>
                        {ds.notice_message}
                      </span>
                    )}
                    {ds.error_message && <span className="text-red-700">{ds.error_message}</span>}
                  </td>
                  <td className="py-2 font-mono text-[10px]">{isOzon ? <>
                    <div>Попытка · {moscowTime(ds.last_attempt_at)}</div>
                    <div>Данные на · {moscowTime(ds.data_as_of)}</div>
                  </> : ds.run_id ? String(ds.run_id).slice(0, 8) : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {settingsList.length > 0 && (
        <div className="border-t pt-3 space-y-2">
          <div data-tour="schedule" className="flex items-center justify-between">
            <h4 className="text-sm font-semibold">Автоматический цикл синхронизации{isYm && " и лимиты API"}</h4>
            <button type="button" onClick={handleSaveSettings} className="rounded-lg border px-3 py-1.5 text-xs font-medium hover:bg-slate-50">
              Сохранить расписание
            </button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b text-left text-[var(--color-on-surface-variant)]">
                  <th className="py-1.5 pr-3">Набор данных</th>
                  <th className="py-1.5 pr-3">Включено</th>
                  <th className="py-1.5 pr-3">Частота (мин.)</th>
                  <th className="py-1.5 pr-3">Глубина (дн.)</th>
                  <th className="py-1.5">Перекрытие возвратов (дн.)</th>
                  {isYm && <>
                    <th className="py-1.5 px-3 whitespace-nowrap">Лимит API</th>
                    <th className="py-1.5">Доступность</th>
                  </>}
                </tr>
              </thead>
              <tbody>
                {settingsList.map((item) => {
                  const quota = isYm && quotaView(quotas?.get(item.dataset), elapsed);
                  return (
                  <tr key={item.dataset} className="border-b border-slate-100">
                    <td className="py-1.5 pr-3">{item.label}</td>
                    <td className="py-1.5 pr-3">
                      <input type="checkbox" checked={Boolean(item.enabled)} onChange={(e) => updateSetting(item.dataset, { enabled: e.target.checked })} />
                    </td>
                    <td className="py-1.5 pr-3">
                      <input type="number" min={15} max={1440} value={item.interval_minutes} onChange={(e) => updateSetting(item.dataset, { interval_minutes: Number(e.target.value) })} className="w-20 rounded border px-1.5 py-0.5" />
                    </td>
                    <td className="py-1.5 pr-3">
                      <input type="number" min={1} max={365} value={item.history_days} onChange={(e) => updateSetting(item.dataset, { history_days: Number(e.target.value) })} className="w-20 rounded border px-1.5 py-0.5" />
                    </td>
                    <td className="py-1.5">
                      <input type="number" min={0} max={30} value={item.overlap_days} onChange={(e) => updateSetting(item.dataset, { overlap_days: Number(e.target.value) })} className="w-20 rounded border px-1.5 py-0.5" />
                    </td>
                    {isYm && <>
                      <td className="py-1.5 px-3 whitespace-nowrap tabular-nums">{quota.limit}</td>
                      <td className={`py-1.5 whitespace-nowrap tabular-nums font-medium ${quota.color}`}>{quota.text}</td>
                    </>}
                  </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {isYm && <p className="text-xs text-[var(--color-on-surface-variant)]">
            Лимиты API действуют для ручных и автоматических загрузок. Финансовый отчёт и загрузка бонусов используют общую квоту. Доступность рассчитана по данным BormoStats.
          </p>}
        </div>
      )}
    </section>
  );
}
