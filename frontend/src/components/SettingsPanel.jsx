import { useEffect, useState } from "react";
import { ChatCircleText, SignOut, Storefront, UserCircle, Warning } from "@phosphor-icons/react";
import MarketplaceConnections from "./MarketplaceConnections.jsx";
import BormoSkladBridgeCard from "./BormoSkladBridgeCard.jsx";
import { SHOP_RENAMED_EVENT } from "./Layout.jsx";
import { useI18n } from "../utils/i18n.jsx";
import {
  getCurrentPrincipal,
  getSettings,
  safeCall,
  setApiBase,
  setApiKey,
  setOrganizationId,
  setRememberKey,
  signOut,
  request,
  subscribeSettings,
  validateApiBase,
} from "../utils/api.js";

const inputClass =
  "w-full px-3 py-2 rounded-lg bg-[var(--color-surface-container)] border border-[var(--color-outline-variant)] text-sm text-[var(--color-on-surface)] placeholder:text-[var(--color-on-surface-variant)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]";

export function usePrincipal() {
  const [principal, setPrincipal] = useState(null);
  const [settings, setSettingsState] = useState(getSettings);

  useEffect(() => subscribeSettings(setSettingsState), []);

  useEffect(() => {
    let cancelled = false;
    if (!settings.apiKey) {
      setPrincipal(null);
      return undefined;
    }
    getCurrentPrincipal()
      .then((data) => { if (!cancelled) setPrincipal(data); })
      .catch(() => { if (!cancelled) setPrincipal(null); });
    return () => { cancelled = true; };
  }, [settings.apiKey, settings.organizationId, settings.apiBase]);

  return { principal, settings };
}

export default function SettingsPanel({ onRestoreHelp }) {
  const { t, lang } = useI18n();
  const { principal, settings } = usePrincipal();
  const [apiBaseInput, setApiBaseInput] = useState(settings.apiBase);
  const [keyInput, setKeyInput] = useState(settings.apiKey);
  const [orgInput, setOrgInput] = useState(settings.organizationId);
  const [baseError, setBaseError] = useState("");
  const [category, setCategory] = useState("all");

  useEffect(() => {
    setKeyInput(settings.apiKey);
    setOrgInput(settings.organizationId);
  }, [settings.apiKey, settings.organizationId]);

  const preview = validateApiBase(apiBaseInput);

  const commitApiBase = () => {
    const result = setApiBase(apiBaseInput);
    setBaseError(result.ok ? "" : t(`common.apiBaseErrors.${result.error}`));
  };

  const canManageShop = Boolean(principal && ["admin", "owner"].includes(principal.role));
  const canChangePassword = Boolean(principal && principal.auth_method !== "admin_key");
  const canManageConnections = Boolean(principal?.role === "owner");
  const hasShopSection = canManageShop || canChangePassword;
  const hasConnectionsSection = canManageShop || canManageConnections;

  const categories = [
    { id: "all", label: t("settingsPage.tabs.all") },
    { id: "account", label: t("settingsPage.tabs.account") },
    ...(hasShopSection ? [{ id: "shop", label: t("settingsPage.tabs.shop") }] : []),
    ...(hasConnectionsSection ? [{ id: "connections", label: t("settingsPage.tabs.connections") }] : []),
  ];

  const activeCategory = categories.some((item) => item.id === category) ? category : "all";
  const showAccount = activeCategory === "all" || activeCategory === "account";
  const showShop = (activeCategory === "all" || activeCategory === "shop") && hasShopSection;
  const showConnections = (activeCategory === "all" || activeCategory === "connections") && hasConnectionsSection;
  const showTopGrid = showAccount || showShop;

  return (
    <div className="max-w-5xl mx-auto space-y-5">
      <div data-tour="settingsCategories" className="flex flex-wrap gap-2 border-b border-[var(--color-outline-variant)] pb-3" role="tablist" aria-label={t("common.settings")}>
        {categories.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={activeCategory === item.id}
            onClick={() => setCategory(item.id)}
            className={`px-3.5 py-1.5 rounded-full text-sm font-medium transition-colors ${
              activeCategory === item.id
                ? "bg-[var(--color-primary)] text-white"
                : "text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>

      <div
        hidden={!showTopGrid}
        aria-hidden={!showTopGrid}
        className={showTopGrid ? `grid grid-cols-1 ${showAccount && showShop ? "xl:grid-cols-2" : ""} gap-5 items-start` : "hidden"}
      >
        <section
          hidden={!showAccount}
          aria-hidden={!showAccount}
          className={`md3-card-elevated p-5 space-y-4 ${showAccount ? "" : "hidden"}`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-[var(--color-on-surface)]">
              {t("settingsPage.sections.account")}
            </h2>
            {onRestoreHelp && (
              <button type="button" onClick={onRestoreHelp} className="text-sm font-bold text-[var(--color-primary)] underline">
                {lang === "ru" ? "Вернуть кнопку обучения" : "Show tour button"}
              </button>
            )}
          </div>

          <div data-tour="profile" className="rounded-lg bg-[var(--color-surface-container)] px-3.5 py-2.5 text-xs text-[var(--color-on-surface-variant)]" aria-live="polite">
            {principal ? (
              <div className="flex items-start gap-2.5">
                <UserCircle size={20} aria-hidden="true" className="shrink-0 mt-0.5" />
                <div className="min-w-0 space-y-0.5">
                  <p className="font-semibold text-sm text-[var(--color-on-surface)] truncate">
                    {principal.auth_method === "admin_key" ? t("common.platformAdmin") : `${t("common.signedInAs")} ${principal.name || principal.email || principal.principal_id}`}
                  </p>
                  <p className="truncate">{principal.organization_id} · {t("common.role")}: {principal.role}</p>
                  {principal.api_key_expires_at && (
                    <p>{t("common.keyExpires")}: {new Date(principal.api_key_expires_at).toLocaleDateString()}</p>
                  )}
                </div>
              </div>
            ) : (
              <p>{t("common.signedOutHint")}</p>
            )}
          </div>

          <label data-tour="apiKey" className="block">
            <span className="text-xs font-semibold text-[var(--color-on-surface-variant)] block mb-1.5">{t("common.adminApiKey")}</span>
            <input
              type="password"
              autoComplete="off"
              value={keyInput}
              onChange={(e) => setKeyInput(e.target.value)}
              onBlur={() => setApiKey(keyInput)}
              onKeyDown={(e) => { if (e.key === "Enter") setApiKey(keyInput); }}
              placeholder={t("common.placeholderKey")}
              className={inputClass}
            />
          </label>
          <label data-tour="remember" className="flex items-center gap-2 text-sm text-[var(--color-on-surface)]">
            <input
              type="checkbox"
              checked={settings.rememberKey}
              onChange={(e) => { setApiKey(keyInput); setRememberKey(e.target.checked); }}
            />
            {t("common.rememberKey")}
          </label>

          {principal?.auth_method === "admin_key" && (
            <label data-tour="organization" className="block">
              <span className="text-xs font-semibold text-[var(--color-on-surface-variant)] block mb-1.5">{t("common.organization")}</span>
              <input
                type="text"
                value={orgInput}
                onChange={(e) => setOrgInput(e.target.value)}
                onBlur={() => setOrganizationId(orgInput)}
                placeholder={t("common.placeholderOrg")}
                className={inputClass}
              />
            </label>
          )}

          <label data-tour="apiBase" className="block">
            <span className="text-xs font-semibold text-[var(--color-on-surface-variant)] block mb-1.5">{t("common.apiBaseUrl")}</span>
            <input
              type="url"
              value={apiBaseInput}
              onChange={(e) => setApiBaseInput(e.target.value)}
              onBlur={commitApiBase}
              placeholder={t("common.placeholderApi")}
              aria-invalid={!!baseError}
              className={inputClass}
            />
            {baseError && <span className="block mt-1 text-xs text-[var(--color-error)]" role="alert">{baseError}</span>}
            {!baseError && preview.ok && preview.crossOrigin && (
              <span className="flex items-center gap-1 mt-1 text-xs text-[var(--color-warning)]">
                <Warning size={14} aria-hidden="true" /> {t("common.crossOriginWarning")}
              </span>
            )}
          </label>

          <p className="text-xs text-[var(--color-on-surface-variant)] leading-relaxed">{t("common.keyNote")}</p>

          <div className="pt-1">
            <button data-tour="logout"
              type="button"
              onClick={() => {
                // end the session on the server too; sign out locally whatever it answers
                request("/api/v1/auth/logout", { method: "POST" }).catch(() => null).finally(() => {
                  signOut();
                  setKeyInput("");
                  setOrgInput("");
                });
              }}
              disabled={!settings.apiKey}
              className="inline-flex items-center justify-center gap-2 w-full sm:w-auto px-4 py-2 rounded-lg text-sm font-medium border border-[var(--color-outline-variant)] text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
            >
              <SignOut size={16} aria-hidden="true" /> {t("common.signOut")}
            </button>
          </div>
        </section>

        <section
          hidden={!showShop}
          aria-hidden={!showShop}
          className={`md3-card-elevated p-5 space-y-5 ${showShop ? "" : "hidden"}`}
        >
          <h2 className="text-sm font-semibold text-[var(--color-on-surface)]">
            {t("settingsPage.sections.shop")}
          </h2>
          {canManageShop && <ShopName initial={principal.organization_name || ""} />}
          {canChangePassword && (
            <div className={canManageShop ? "border-t border-[var(--color-outline-variant)] pt-4" : ""}>
              <PasswordChange />
            </div>
          )}
        </section>
      </div>

      <div
        hidden={!showConnections}
        aria-hidden={!showConnections}
        className={`space-y-5 ${showConnections ? "" : "hidden"}`}
      >
        {canManageConnections && (
          <div className="md3-card-elevated p-5">
            <MarketplaceConnections key={principal.organization_id} principal={principal} />
          </div>
        )}
        {canManageShop && <BormoSkladBridgeCard />}
        {canManageShop && <LlamaCppReviewSettings />}
      </div>
    </div>
  );
}

function LlamaCppReviewSettings() {
  const { t } = useI18n();
  const [reviewSettings, setReviewSettings] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  useEffect(() => {
    let cancelled = false;
    safeCall(() => request("/api/v1/reviews/settings", { admin: true })).then((res) => {
      if (!cancelled && res.ok) setReviewSettings(res.data);
    });
    return () => { cancelled = true; };
  }, []);

  if (!reviewSettings) return null;

  const enabled = !!(reviewSettings.auto_enabled && reviewSettings.llama_cpp_enabled);
  const ratings = ["1", "2", "3", "4", "5"];
  const withLlamaDefaults = (map) =>
    Object.fromEntries(ratings.map((r) => [r, !map?.[r] || map[r] === "off" ? "llama_cpp" : map[r]]));

  const toggle = async (checked) => {
    setBusy(true);
    setMessage("");
    const next = checked
      ? {
          ...reviewSettings,
          auto_enabled: true,
          llama_cpp_enabled: true,
          auto_with_text_enabled: true,
          modes: withLlamaDefaults(reviewSettings.modes),
          text_modes: withLlamaDefaults(reviewSettings.text_modes),
        }
      : {
          ...reviewSettings,
          auto_enabled: false,
          llama_cpp_enabled: false,
        };
    const res = await safeCall(() =>
      request("/api/v1/reviews/settings", { method: "PUT", admin: true, body: next })
    );
    setBusy(false);
    if (res.ok) {
      setReviewSettings(res.data);
      setMessage(t("common.saved"));
    } else {
      setMessage(res.error);
    }
  };

  return (
    <div className="md3-card-elevated p-5 space-y-2.5">
      <p className="flex items-center gap-1.5 text-sm font-semibold text-[var(--color-on-surface)]">
        <ChatCircleText size={16} aria-hidden="true" className="text-[var(--color-primary)]" /> {t("reviews.llamaCppTitle")}
      </p>
      <label className="flex items-start gap-2 text-xs text-[var(--color-on-surface)] cursor-pointer">
        <input
          type="checkbox"
          className="mt-0.5 h-4 w-4 accent-[var(--color-primary)]"
          checked={enabled}
          disabled={busy}
          onChange={(e) => toggle(e.target.checked)}
        />
        <span>{t("reviews.llamaCppToggle")}</span>
      </label>
      <p className="text-xs text-[var(--color-on-surface-variant)] leading-relaxed">
        {t("reviews.llamaCppHint")}
      </p>
      <div className="flex items-center justify-between gap-2">
        <a href="#/reviews" className="text-xs font-medium text-[var(--color-primary)] hover:underline">
          {t("reviews.configureByRating")}
        </a>
        {message && <span className="text-xs text-[var(--color-on-surface-variant)]" role="status">{message}</span>}
      </div>
    </div>
  );
}

function ShopName({ initial }) {
  const { t } = useI18n();
  const [name, setName] = useState(initial);
  const [savedName, setSavedName] = useState(initial);
  const [message, setMessage] = useState("");
  useEffect(() => {
    setName(initial);
    setSavedName(initial);
  }, [initial]);

  const submit = (event) => {
    event.preventDefault();
    request("/api/v1/users/me/organization", { method: "PUT", admin: true, body: { name } })
      .then((org) => {
        const nextName = org?.name ?? name.trim();
        setName(nextName);
        setSavedName(nextName);
        setMessage(t("common.saved"));
        window.dispatchEvent(new CustomEvent(SHOP_RENAMED_EVENT, { detail: nextName }));
      })
      .catch((err) => setMessage(err.message));
  };

  return (
    <form onSubmit={submit} className="space-y-2">
      <label className="block">
        <span className="flex items-center gap-1 text-xs font-semibold text-[var(--color-on-surface-variant)] mb-1.5">
          <Storefront size={14} aria-hidden="true" /> {t("common.shopName")}
        </span>
        <input type="text" maxLength={255} value={name} onChange={(e) => setName(e.target.value)} className={inputClass} />
      </label>
      <button type="submit" disabled={!name.trim() || name.trim() === savedName.trim()} className="w-full sm:w-auto px-4 py-2 rounded-lg text-sm font-medium border border-[var(--color-outline-variant)] hover:bg-[var(--color-surface-container)] disabled:opacity-50">
        {t("common.save")}
      </button>
      {message && <p className="text-xs text-[var(--color-on-surface-variant)]" role="status">{message}</p>}
    </form>
  );
}

function PasswordChange() {
  const { t } = useI18n();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [message, setMessage] = useState("");

  const submit = (event) => {
    event.preventDefault();
    request("/api/v1/auth/password", {
      method: "POST",
      body: { current_password: current, new_password: next },
    })
      .then(() => { setMessage(t("login.passwordChanged")); setCurrent(""); setNext(""); })
      .catch((err) => setMessage(err.status === 400 ? t("login.currentWrong") : err.status === 422 ? t("login.tooShort") : err.message));
  };

  return (
    <form onSubmit={submit} className="space-y-2">
      <p className="text-sm font-medium text-[var(--color-on-surface)]">{t("login.changePassword")}</p>
      <input type="password" autoComplete="current-password" placeholder={t("login.currentPassword")} value={current} onChange={(e) => setCurrent(e.target.value)} className={inputClass} />
      <input type="password" autoComplete="new-password" placeholder={t("login.newPassword")} value={next} onChange={(e) => setNext(e.target.value)} className={inputClass} />
      <button type="submit" disabled={next.length < 8} className="w-full sm:w-auto px-4 py-2 rounded-lg text-sm font-medium border border-[var(--color-outline-variant)] hover:bg-[var(--color-surface-container)] disabled:opacity-50">
        {t("login.savePassword")}
      </button>
      {message && <p className="text-xs text-[var(--color-on-surface-variant)]">{message}</p>}
    </form>
  );
}
