import { useCallback, useEffect, useState } from "react";
import {
  ArrowSquareOut,
  ArrowsClockwise,
  CheckCircle,
  Copy,
  Key,
  Lightning,
  Plug,
  PlugsConnected,
} from "@phosphor-icons/react";
import { request } from "../utils/api.js";
import { BRIDGE_STATUS_CHANGED_EVENT } from "./Layout.jsx";

const SYNC_OPTION_LABELS = [
  ["sync_cogs", "Себестоимость FIFO/AVCO и защита Репрайсера"],
  ["sync_fbo_stocks", "Зеркалирование остатков FBO в ERP"],
  ["delegate_fbs_stocks", "Единый FBS-пуш остатков через BormoSklad"],
  ["sync_realization", "Выгрузка отчётов реализации (Отчёт комиссионера)"],
  ["sync_opex_expenses", "Приём OPEX-расходов из банка/кассы в P&L"],
  ["sync_supply_planning", "Остатки ERP и черновики заказов поставщикам"],
  ["sync_pim_catalog", "Синхронизация каталога и весогабаритов PIM"],
];

const inputClass =
  "min-w-0 w-full px-3 py-2 rounded-lg bg-[var(--color-surface-container)] border border-[var(--color-outline-variant)] text-base sm:text-sm text-[var(--color-on-surface)] placeholder:text-[var(--color-on-surface-variant)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]";

export default function BormoSkladBridgeCard() {
  const [status, setStatus] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [peerUrl, setPeerUrl] = useState("");
  const [pairingCode, setPairingCode] = useState("");
  const [generatedCode, setGeneratedCode] = useState(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const loadStatus = useCallback(async () => {
    try {
      const data = await request("/api/v1/bridge/status");
      setStatus(data);
      window.dispatchEvent(new CustomEvent(BRIDGE_STATUS_CHANGED_EVENT, { detail: data }));
      const discovered = data?.auto_discovered_peer_url || data?.peer_base_url || "";
      if (discovered) {
        setPeerUrl((prev) => prev || discovered);
      }
    } catch (err) {
      setError(err.message || "Не удалось загрузить статус BormoBridge");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadStatus();
  }, [loadStatus]);

  const handlePing = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await request("/api/v1/bridge/ping", { method: "POST" });
      if (res?.ok) {
        setNotice(`Связь с BormoSklad активна (${res.latency_ms} мс)`);
      } else {
        setError(res?.error || "Сервер BormoSklad не отвечает");
      }
    } catch (err) {
      setError(err.message || "Ошибка проверки соединения");
    } finally {
      setBusy(false);
    }
  };

  const handleConnect = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await request("/api/v1/bridge/connect", {
        method: "POST",
        admin: true,
        body: {
          peer_base_url: peerUrl.trim() || null,
          pairing_code: pairingCode.trim() || null,
        },
      });
      setStatus(res);
      window.dispatchEvent(new CustomEvent(BRIDGE_STATUS_CHANGED_EVENT, { detail: res }));
      setNotice("Интеграция с BormoSklad успешно подключена");
    } catch (err) {
      setError(err.message || "Ошибка подключения к BormoSklad");
    } finally {
      setBusy(false);
    }
  };

  const handleGeneratePairing = async () => {
    setBusy(true);
    setError("");
    try {
      const res = await request("/api/v1/bridge/pairing-code", {
        method: "POST",
        admin: true,
      });
      setGeneratedCode(res);
    } catch (err) {
      setError(err.message || "Не удалось сгенерировать код привязки");
    } finally {
      setBusy(false);
    }
  };

  const handleToggleOption = async (key) => {
    if (!status?.sync_options) return;
    const nextOptions = {
      ...status.sync_options,
      [key]: !status.sync_options[key],
    };
    setBusy(true);
    setError("");
    try {
      const res = await request("/api/v1/bridge/options", {
        method: "PUT",
        admin: true,
        body: nextOptions,
      });
      setStatus(res);
    } catch (err) {
      setError(err.message || "Не удалось обновить настройки синхронизации");
    } finally {
      setBusy(false);
    }
  };

  const handleSyncNow = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await request("/api/v1/bridge/sync-now", { method: "POST" });
      setNotice(
        `Синхронизация завершена: COGS ${res.cogs_synced}, OPEX ${res.opex_synced}, FBO ${res.fbo_stocks_pushed}`,
      );
      await loadStatus();
    } catch (err) {
      setError(err.message || "Ошибка синхронизации");
    } finally {
      setBusy(false);
    }
  };

  const handleDisconnect = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await request("/api/v1/bridge/disconnect", {
        method: "POST",
        admin: true,
      });
      setStatus(res);
      window.dispatchEvent(new CustomEvent(BRIDGE_STATUS_CHANGED_EVENT, { detail: res }));
      setNotice("Интеграция отключена. Все загруженные данные сохранены.");
    } catch (err) {
      setError(err.message || "Ошибка при отключении моста");
    } finally {
      setBusy(false);
    }
  };

  if (loading) {
    return (
      <div className="md3-card-elevated p-4 text-xs text-[var(--color-on-surface-variant)]">
        Загрузка статуса BormoBridge…
      </div>
    );
  }

  const connected = Boolean(status?.connected);

  return (
    <div className="md3-card-elevated @container min-w-0 p-3 space-y-3 [overflow-wrap:anywhere]">
      <div data-tour="sklad" className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-[var(--color-on-surface)]">
          <PlugsConnected size={18} aria-hidden className="shrink-0 text-[var(--color-primary)]" />
          BormoSklad ERP
        </h3>
        {connected ? (
          <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-medium bg-emerald-100 text-emerald-800">
            <CheckCircle size={13} weight="fill" />
            Активно
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-medium bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)]">
            Не подключено
          </span>
        )}
      </div>
      <p className="text-xs leading-relaxed text-[var(--color-on-surface-variant)]">
        BormoBridge v1 передаёт между системами данные о себестоимости, расходах и остатках, а также черновики заказов.
      </p>

      {error && (
        <div className="rounded-lg border border-red-400/40 bg-red-500/10 px-3 py-2 text-xs text-red-700">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-lg border border-emerald-400/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-800">
          {notice}
        </div>
      )}

      {!connected ? (
        <div className="space-y-3">
          <div className="grid grid-cols-1 @lg:grid-cols-2 items-end gap-3">
            <label className="grid min-w-0 gap-1.5">
              <span className="text-xs font-medium text-[var(--color-on-surface-variant)]">
                URL сервера BormoSklad
              </span>
              <input
                type="url"
                value={peerUrl}
                onChange={(e) => setPeerUrl(e.target.value)}
                placeholder="https://sklad.example"
                className={inputClass}
              />
            </label>
            <label className="grid min-w-0 gap-1.5">
              <span className="text-xs font-medium text-[var(--color-on-surface-variant)]">
                Код привязки (необязательно)
              </span>
              <input
                type="text"
                value={pairingCode}
                onChange={(e) => setPairingCode(e.target.value)}
                placeholder="bbp_…"
                className={`${inputClass} font-mono`}
              />
            </label>
          </div>

          <div className="flex flex-col @lg:flex-row gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={handleConnect}
              className="inline-flex items-center justify-center gap-2 px-3 py-2 rounded-lg text-sm font-medium bg-[var(--color-primary)] text-white hover:opacity-90 disabled:opacity-50"
            >
              <Lightning size={16} weight="fill" aria-hidden className="shrink-0" />
              Подключить
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={handleGeneratePairing}
              className="inline-flex items-center justify-center gap-2 px-3 py-2 rounded-lg text-sm font-medium border border-[var(--color-outline-variant)] hover:bg-[var(--color-surface-container)] disabled:opacity-50"
            >
              <Key size={16} aria-hidden className="shrink-0" />
              Создать код
            </button>
          </div>

          {generatedCode && (
            <div className="flex items-center justify-between gap-2 rounded-lg bg-[var(--color-surface-container)] p-2.5 text-xs">
              <code className="font-mono break-all select-all">{generatedCode.pairing_code}</code>
              <button
                type="button"
                aria-label="Скопировать код привязки"
                onClick={() => navigator.clipboard?.writeText(generatedCode.pairing_code)}
                className="p-1.5 rounded hover:bg-[var(--color-surface)]"
              >
                <Copy size={14} />
              </button>
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--color-on-surface-variant)]">
            <div className="flex flex-wrap items-center gap-3">
              <span>
                Сервер: <strong className="text-[var(--color-on-surface)]">{status.peer_base_url}</strong>
              </span>
              {status.peer_base_url && (
                <a
                  href={status.peer_base_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-[var(--color-primary)] hover:underline"
                >
                  Открыть склад <ArrowSquareOut size={12} />
                </a>
              )}
            </div>
            <div className="flex flex-wrap gap-3">
              <span>SKU FIFO: <strong>{status.synced_cogs_count ?? 0}</strong></span>
              <span>OPEX: <strong>{status.synced_opex_count ?? 0}</strong></span>
              <span>FBO-склады: <strong>{status.fbo_mirror_warehouses_count ?? 0}</strong></span>
              {status.last_synced_at && (
                <span>
                  Синхронизация:{" "}
                  <strong>{new Date(status.last_synced_at).toLocaleString("ru-RU")}</strong>
                </span>
              )}
            </div>
          </div>

          {status.last_error && (
            <div className="rounded-lg border border-amber-400/50 bg-amber-500/10 px-3 py-2 text-xs text-amber-800">
              Последняя ошибка синхронизации: {status.last_error}
            </div>
          )}

          <div className="grid grid-cols-1 @lg:grid-cols-2 gap-2 pt-1">
            {SYNC_OPTION_LABELS.map(([key, label]) => (
              <label
                key={key}
                className="flex items-center gap-2 text-xs text-[var(--color-on-surface)] cursor-pointer select-none"
              >
                <input
                  type="checkbox"
                  checked={Boolean(status.sync_options?.[key])}
                  disabled={busy}
                  onChange={() => handleToggleOption(key)}
                  className="shrink-0 rounded border-[var(--color-outline)]"
                />
                <span>{label}</span>
              </label>
            ))}
          </div>

          <div className="flex flex-col @lg:flex-row @lg:flex-wrap gap-2 pt-1">
            <button
              type="button"
              disabled={busy}
              onClick={handleSyncNow}
              className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-medium bg-[var(--color-primary)] text-white hover:opacity-90 disabled:opacity-50"
            >
              <ArrowsClockwise size={14} aria-hidden className="shrink-0" />
              Синхронизировать сейчас
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={handlePing}
              className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-medium border border-[var(--color-outline-variant)] hover:bg-[var(--color-surface-container)] disabled:opacity-50"
            >
              Проверить связь
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={handleDisconnect}
              className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-medium border border-red-400/50 text-red-700 hover:bg-red-500/10 disabled:opacity-50"
            >
              <Plug size={14} aria-hidden className="shrink-0" />
              Отключить интеграцию (без потери данных)
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
