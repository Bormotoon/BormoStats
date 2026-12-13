import { useEffect, useState } from "react";
import { useI18n } from "../utils/i18n.jsx";
import { request } from "../utils/api.js";

const MARKETS = {
  wb: {
    name: "Wildberries",
    fields: ["WB_TOKEN_STATISTICS", "WB_TOKEN_ANALYTICS", "WB_TOKEN_FINANCE",
      "WB_TOKEN_CONTENT", "WB_TOKEN_FEEDBACKS", "WB_TOKEN_MARKETPLACE",
      "WB_TOKEN_PRICES", "WB_TOKEN_PROMOTION"],
  },
  ozon: {
    name: "Ozon",
    fields: ["OZON_CLIENT_ID", "OZON_API_KEY", "OZON_PERF_CLIENT_ID", "OZON_PERF_CLIENT_SECRET"],
  },
  ym: {
    nameKey: "marketplace.ym",
    fields: ["YM_API_KEY", "YM_BUSINESS_ID", "YM_CAMPAIGN_ID", "YM_API_KEY_PRICING", "YM_API_KEY_REVIEWS"],
  },
};
const IDENTITY_FIELDS = new Set(["OZON_CLIENT_ID", "YM_BUSINESS_ID", "YM_CAMPAIGN_ID"]);
const ID_FIELDS = new Set([...IDENTITY_FIELDS, "OZON_PERF_CLIENT_ID"]);

const fieldClass = "w-full px-3 py-2 rounded-lg bg-[var(--color-surface-container)] border border-[var(--color-outline-variant)] text-sm text-[var(--color-on-surface)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-60";
const buttonClass = "px-3 py-2 rounded-lg border border-[var(--color-outline-variant)] text-sm font-medium disabled:opacity-60 focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]";

function ConnectionForm({ connection, onSaved }) {
  const { t } = useI18n();
  const [changes, setChanges] = useState({});
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const market = MARKETS[connection.marketplace];
  const configured = connection.configured || {};
  const hasSecret = market.fields.some((key) => !IDENTITY_FIELDS.has(key) && configured[key]);

  const save = async (disconnect = false) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const saved = await request("/api/v1/marketplace-credentials/" + connection.marketplace, {
        method: "PUT",
        body: {
          revision: connection.revision,
          values: disconnect ? {} : changes,
          disconnect,
        },
      });
      setChanges({});
      setConfirmDisconnect(false);
      setMessage(t(disconnect ? "marketplaceConnections.disconnected" : "marketplaceConnections.saved"));
      onSaved(saved);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <details className="rounded-lg border border-[var(--color-outline-variant)]">
      <summary className="cursor-pointer px-3 py-2 text-sm font-medium">
        {market.nameKey ? t(market.nameKey) : market.name} — {t(connection.manageable ? hasSecret ? "marketplaceConnections.configured" : "marketplaceConnections.notConfigured" : "marketplaceConnections.unavailable")}
      </summary>
      {!connection.manageable ? (
        <p className="px-3 pb-3 text-xs text-[var(--color-on-surface-variant)]">{t("marketplaceConnections.notOwned")}</p>
      ) : (
        <form className="p-4 space-y-4" onSubmit={(event) => { event.preventDefault(); save(); }}>
          {connection.source === "env" && hasSecret && <p className="text-xs text-[var(--color-on-surface-variant)]">{t("marketplaceConnections.legacy")}</p>}
          <p className="text-xs text-[var(--color-on-surface-variant)]">{t("marketplaceConnections.sameSeller")}</p>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {market.fields.map((key) => {
            const locked = IDENTITY_FIELDS.has(key) && configured[key];
            const changed = Object.hasOwn(changes, key);
            return (
              <div key={key} className="space-y-1">
                <label className="block space-y-1 text-xs font-medium">
                  <span>{t("marketplaceConnections.fields." + key)}</span>
                  <input
                    className={fieldClass}
                    type={ID_FIELDS.has(key) ? "text" : "password"}
                    autoComplete="off"
                    spellCheck={false}
                    maxLength={8192}
                    disabled={busy || locked}
                    value={changes[key] ?? ""}
                    placeholder={t(configured[key] ? "marketplaceConnections.hidden" : "marketplaceConnections.empty")}
                    onChange={(e) => {
                      const value = e.target.value;
                      setChanges((previous) => {
                        const next = { ...previous };
                        if (value) next[key] = value;
                        else delete next[key];
                        return next;
                      });
                    }}
                  />
                </label>
                {!locked && (configured[key] || changed) && (
                  <div className="flex flex-wrap gap-2 items-center text-xs">
                    {configured[key] && !changed && <button type="button" disabled={busy} className="underline" onClick={() => setChanges((old) => ({ ...old, [key]: "" }))}>{t("marketplaceConnections.clearField")}</button>}
                    {changed && <button type="button" disabled={busy} className="underline" onClick={() => setChanges((old) => { const next = { ...old }; delete next[key]; return next; })}>{t("marketplaceConnections.undo")}</button>}
                    {changed && changes[key] === "" && <span>{t("marketplaceConnections.willClear")}</span>}
                  </div>
                )}
              </div>
            );
          })}
          </div>
          {error && <p role="alert" className="text-sm text-[var(--color-error)]">{error}</p>}
          {message && <p role="status" className="text-sm">{message}</p>}
          <div className="flex flex-wrap gap-2">
            <button type="submit" className={buttonClass + " w-full sm:w-auto bg-[var(--color-primary)] text-[var(--color-on-primary)]"} disabled={busy || !Object.keys(changes).length}>
              {t("marketplaceConnections.save")}
            </button>
            {hasSecret && !confirmDisconnect && <button type="button" className={buttonClass + " w-full sm:w-auto"} disabled={busy} onClick={() => setConfirmDisconnect(true)}>{t("marketplaceConnections.disconnect")}</button>}
          </div>
          {confirmDisconnect && (
            <div className="space-y-2">
              <p className="text-xs">{t("marketplaceConnections.disconnectConfirm")}</p>
              <div className="flex flex-wrap gap-2">
                <button type="button" className={buttonClass} disabled={busy} onClick={() => save(true)}>{t("marketplaceConnections.disconnect")}</button>
                <button type="button" className={buttonClass} disabled={busy} onClick={() => setConfirmDisconnect(false)}>{t("marketplaceConnections.cancel")}</button>
              </div>
            </div>
          )}
        </form>
      )}
    </details>
  );
}

export default function MarketplaceConnections({ principal }) {
  const { t } = useI18n();
  const [connections, setConnections] = useState(null);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let active = true;
    setConnections(null);
    setError("");
    request("/api/v1/marketplace-credentials")
      .then((data) => { if (active) setConnections(data); })
      .catch((err) => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [principal.organization_id, principal.principal_id, reload]);

  return (
    <section className="space-y-3">
      <h2 data-tour="connections" className="text-sm font-semibold">{t("marketplaceConnections.title")}</h2>
      <p className="text-xs text-[var(--color-on-surface-variant)]">{t("marketplaceConnections.hint")}</p>
      {error && <div role="alert" className="space-y-2 text-xs text-[var(--color-error)]">{error}<button type="button" className="block underline" onClick={() => setReload((v) => v + 1)}>{t("marketplaceConnections.reload")}</button></div>}
      {!error && !connections && <p role="status" className="text-xs">{t("marketplaceConnections.loading")}</p>}
      {connections?.filter((connection) => MARKETS[connection.marketplace]).map((connection) => (
        <ConnectionForm key={connection.marketplace} connection={connection}
          onSaved={(saved) => setConnections((old) => old.map((item) => item.marketplace === saved.marketplace ? saved : item))} />
      ))}
    </section>
  );
}
