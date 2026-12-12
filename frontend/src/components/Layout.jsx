import { useState, useEffect } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { motion, AnimatePresence, useReducedMotion } from "motion/react";
import { useI18n } from "../utils/i18n.jsx";
import AccountSwitcher from "./AccountSwitcher.jsx";
import SettingsPanel from "./SettingsPanel.jsx";
import FreshnessBanner from "./FreshnessBanner.jsx";
import { getCurrentPrincipal, request } from "../utils/api.js";

export const SHOP_RENAMED_EVENT = "bormostats:shop-renamed";
export const BRIDGE_STATUS_CHANGED_EVENT = "bormostats:bridge-status-changed";
import {
  ChartLineUp, ShoppingCart, Warehouse, Funnel, Megaphone,
  Target, Drop, ListChecks, ShieldCheck, Monitor, CurrencyCircleDollar, CurrencyRub, Tag, ChartBar, ChartPie,
  Gear, List, ArrowClockwise, ArrowSquareOut, Translate, Notepad, Plugs, Wallet, ClockCounterClockwise, Storefront, ChatCircleText,
} from "@phosphor-icons/react";

const NAV_ITEMS = [
  { id: "economics", icon: CurrencyRub },
  { id: "dashboard", icon: ChartLineUp },
  { id: "sales", icon: ShoppingCart },
  { id: "finance", icon: Wallet },
  { id: "stocks", icon: Warehouse },
  { id: "funnel", icon: Funnel },
  { id: "ads", icon: Megaphone },
  { id: "reviews", icon: ChatCircleText },
  { id: "bidder", icon: CurrencyCircleDollar },
  { id: "pricing", icon: CurrencyRub },
  { id: "repricer", icon: Tag },
  { id: "pnl", icon: ChartBar },
  { id: "abcXyz", icon: ChartPie },
  { id: "kpis", icon: Target },
  { id: "history", icon: ClockCounterClockwise },
  { id: "watermarks", icon: Drop },
  { id: "pim", icon: Notepad },
  { id: "taxes", icon: CurrencyRub },
  { id: "salesMonthly", icon: ShoppingCart },
  { id: "integrations", icon: Plugs },
  { id: "taskRuns", icon: ListChecks },
  { id: "adminActions", icon: ShieldCheck },
  { id: "system", icon: Monitor },
];

// pages served by /api/v1/admin, which only the platform master key may call
const PLATFORM_ONLY = new Set(["watermarks", "taskRuns", "adminActions"]);

const GLOBAL_FILTER_KEYS = ["dateFrom", "dateTo", "marketplace", "accountId"];

export default function Layout({ children, onReload, onRestoreHelp }) {
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const reduceMotion = useReducedMotion();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const currentPath = location.pathname.replace(/^\/+/, "").split("/")[0] || "dashboard";
  const [platformAdmin, setPlatformAdmin] = useState(false);
  const [shopName, setShopName] = useState("");
  const [skladUrl, setSkladUrl] = useState("");
  const { t, lang, setLang } = useI18n();

  const preservedQuery = (() => {
    const next = new URLSearchParams();
    for (const key of GLOBAL_FILTER_KEYS) {
      const value = searchParams.get(key);
      if (value) next.set(key, value);
    }
    const qs = next.toString();
    return qs ? `?${qs}` : "";
  })();

  useEffect(() => {
    getCurrentPrincipal()
      .then((me) => {
        setPlatformAdmin(me?.auth_method === "admin_key");
        setShopName(me?.organization_name || "");
      })
      .catch(() => setPlatformAdmin(false));
    // the settings panel renames the shop
    const onRename = (e) => setShopName(e.detail || "");
    window.addEventListener(SHOP_RENAMED_EVENT, onRename);

    // BormoBridge connection state for "Открыть склад" quick-launch button
    const applyBridge = (data) => {
      if (data?.connected && data?.peer_base_url) {
        setSkladUrl(data.peer_base_url);
      } else {
        setSkladUrl("");
      }
    };
    request("/api/v1/bridge/status").then(applyBridge).catch(() => setSkladUrl(""));
    const onBridgeChange = (e) => applyBridge(e.detail);
    window.addEventListener(BRIDGE_STATUS_CHANGED_EVENT, onBridgeChange);

    return () => {
      window.removeEventListener(SHOP_RENAMED_EVENT, onRename);
      window.removeEventListener(BRIDGE_STATUS_CHANGED_EVENT, onBridgeChange);
    };
  }, []);

  const toggleLang = () => setLang(lang === "ru" ? "en" : "ru");

  return (
    <div className="flex h-full bg-[var(--color-surface)]">
      <AnimatePresence>
        {sidebarOpen && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="fixed inset-0 z-30 bg-black/20 lg:hidden"
            onClick={() => setSidebarOpen(false)}
          />
        )}
      </AnimatePresence>

      <aside
        className={`fixed lg:static inset-y-0 left-0 z-40 w-64 flex flex-col border-r border-[var(--color-outline-variant)] bg-white transition-transform duration-300 ${
          sidebarOpen ? "translate-x-0" : "-translate-x-full lg:translate-x-0"
        }`}
      >
        <div className="flex items-center gap-3 px-4 pt-5 pb-4 border-b border-[var(--color-outline-variant)]">
          <div className="w-9 h-9 rounded-xl bg-[var(--color-primary)] flex items-center justify-center font-extrabold text-sm text-white shrink-0">
            BS
          </div>
          <div>
            <p className="font-bold text-sm leading-tight text-[var(--color-on-surface)]">{t("brand.name")}</p>
            <p className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">{t("brand.tagline")}</p>
          </div>
        </div>

        <nav className="min-h-20 flex-1 overflow-y-auto overscroll-contain px-2 py-3 space-y-0.5">
          {NAV_ITEMS.filter((item) => platformAdmin || !PLATFORM_ONLY.has(item.id)).map((item) => {
            const Icon = item.icon;
            const isActive = currentPath === item.id;
            return (
              <Link
                key={item.id}
                to={`/${item.id}${preservedQuery}`}
                onClick={() => setSidebarOpen(false)}
                className={`flex items-center gap-3 px-3 py-2 rounded-xl text-sm font-medium transition-all duration-150 ${
                  isActive
                    ? "bg-[var(--color-primary-container)] text-[var(--color-on-primary-container)]"
                    : "text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] hover:text-[var(--color-on-surface)]"
                }`}
              >
                <Icon size={18} weight={isActive ? "fill" : "regular"} />
                <span>{t(`nav.${item.id}`)}</span>
              </Link>
            );
          })}
        </nav>

        <div className="px-2 pb-3 space-y-0.5">
          <button
            data-tour="settings"
            onClick={() => setSettingsOpen(!settingsOpen)}
            aria-expanded={settingsOpen}
            className={`flex items-center gap-3 w-full px-3 py-2 rounded-xl text-sm font-medium transition-all duration-150 ${
              settingsOpen
                ? "bg-[var(--color-primary-container)] text-[var(--color-on-primary-container)]"
                : "text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] hover:text-[var(--color-on-surface)]"
            }`}
          >
            <Gear size={18} weight={settingsOpen ? "fill" : "regular"} />
            <span>{t("common.settings")}</span>
          </button>
          <button
            onClick={toggleLang}
            className="flex items-center gap-3 w-full px-3 py-2 rounded-xl text-sm font-medium text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] hover:text-[var(--color-on-surface)] transition-all duration-150"
          >
            <Translate size={18} />
            <span>{lang === "ru" ? "English" : "Русский"}</span>
          </button>
        </div>

        <AnimatePresence>
          {settingsOpen && (
            <motion.section
              aria-label={t("common.settings")}
              tabIndex={0}
              initial={{ height: reduceMotion ? "60%" : "0%", opacity: 0 }}
              animate={{ height: "60%", opacity: 1 }}
              transition={{ duration: reduceMotion ? 0.15 : 0.6, ease: [0.35, 0, 0.25, 1] }}
              exit={{ height: reduceMotion ? "60%" : "0%", opacity: 0, transition: { duration: reduceMotion ? 0.1 : 0.4, ease: "easeInOut" } }}
              className="min-h-0 max-h-fit overflow-y-auto overscroll-contain border-t border-[var(--color-outline-variant)] focus-visible:-outline-offset-2"
            >
              <SettingsPanel onRestoreHelp={onRestoreHelp} />
            </motion.section>
          )}
        </AnimatePresence>
      </aside>

      <main className="flex-1 flex flex-col min-w-0 overflow-hidden">
        <header className="flex items-center justify-between gap-4 px-4 lg:px-6 py-3 border-b border-[var(--color-outline-variant)] bg-white shrink-0">
          <div className="flex items-center gap-3 min-w-0">
            <button
              onClick={() => setSidebarOpen(true)}
              aria-label={lang === "ru" ? "Открыть меню" : "Open menu"}
              className="lg:hidden p-2 rounded-lg hover:bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)]"
            >
              <List size={20} />
            </button>
            <div className="min-w-0">
              <h1 data-tour="title" className="text-lg font-bold tracking-tight text-[var(--color-on-surface)] truncate">
                {t(`pageTitles.${currentPath}`)}
              </h1>
              <p className="text-xs text-[var(--color-on-surface-variant)] truncate mt-0.5">
                {t(`pageSubtitles.${currentPath}`)}
              </p>
            </div>
          </div>

          <div data-tour="toolbar" className="flex items-center gap-2 shrink-0">
            {skladUrl && (
              <a
                data-tour="warehouseLink"
                href={skladUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-[var(--color-primary)]/40 bg-[var(--color-primary)]/10 text-xs font-semibold text-[var(--color-primary)] hover:bg-[var(--color-primary)]/20 transition-colors whitespace-nowrap"
                title={lang === "ru" ? "Открыть BormoSklad в новой вкладке" : "Open BormoSklad in a new tab"}
              >
                <Warehouse size={15} weight="duotone" aria-hidden="true" />
                <span>{lang === "ru" ? "Открыть склад" : "Open Warehouse"}</span>
                <ArrowSquareOut size={13} aria-hidden="true" />
              </a>
            )}
            {shopName && (
              <span className="hidden sm:flex items-center gap-2 px-3 py-1.5 rounded-lg bg-[var(--color-primary-container)] text-sm font-bold text-[var(--color-on-primary-container)] max-w-[220px]" title={t("common.shop")}>
                <Storefront size={16} weight="fill" aria-hidden="true" />
                <span className="truncate">{shopName}</span>
              </span>
            )}
            <AccountSwitcher />
            <button
              onClick={onReload}
              className="p-2 rounded-lg hover:bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)] transition-colors"
              title={t("common.reload")}
            >
              <ArrowClockwise size={18} />
            </button>
            <button
              onClick={toggleLang}
              className="p-2 rounded-lg hover:bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)] transition-colors"
              title={t("common.language")}
            >
              <Translate size={18} />
            </button>
          </div>
        </header>

        <FreshnessBanner lang={lang} />

        <div className={`relative min-h-0 flex-1 overflow-auto p-4 lg:p-6 ${onRestoreHelp ? "" : "pb-20 lg:pb-20"}`}>
          {children}
        </div>
      </main>
    </div>
  );
}
