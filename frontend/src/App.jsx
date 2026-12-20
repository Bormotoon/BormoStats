import { useState, useEffect, useCallback } from "react";
import { useLocation } from "react-router-dom";
import { motion, AnimatePresence } from "motion/react";
import { I18nProvider, useI18n } from "./utils/i18n.jsx";
import Layout from "./components/Layout.jsx";
import PageHelp, { useHelpPreference } from "./guide/PageHelp.jsx";
import FiltersBar from "./components/FiltersBar.jsx";
import Dashboard from "./pages/Dashboard.jsx";
import Sales from "./pages/Sales.jsx";
import Stocks from "./pages/Stocks.jsx";
import Funnel from "./pages/Funnel.jsx";
import AbcXyz from "./pages/AbcXyz.jsx";
import Ads from "./pages/Ads.jsx";
import Bidder from "./pages/Bidder.jsx";
import PnL from "./pages/PnL.jsx";
import Economics from "./pages/Economics.jsx";
import Rnp from "./pages/Rnp.jsx";
import Finance from "./pages/Finance.jsx";
import Cashflow from "./pages/Cashflow.jsx";
import Balance from "./pages/Balance.jsx";
import History from "./pages/History.jsx";
import Login from "./pages/Login.jsx";
import Repricer from "./pages/Repricer.jsx";
import Pricing from "./pages/Pricing.jsx";
import Reviews from "./pages/Reviews.jsx";
import KPIs from "./pages/KPIs.jsx";
import Watermarks from "./pages/Watermarks.jsx";
import TaskRuns from "./pages/TaskRuns.jsx";
import AdminActions from "./pages/AdminActions.jsx";
import System from "./pages/System.jsx";
import Pim from "./pages/Pim.jsx";
import Taxes from "./pages/Taxes.jsx";
import SalesMonthly from "./pages/SalesMonthly.jsx";
import Integrations from "./pages/Integrations.jsx";
import SettingsPanel from "./components/SettingsPanel.jsx";
import { loadSettings, getTheme, getSettings, subscribeSettings } from "./utils/api.js";
loadSettings();

const PAGES = {
  rnp: Rnp,
  economics: Economics,
  dashboard: Dashboard,
  sales: Sales,
  finance: Finance,
  cashflow: Cashflow,
  balance: Balance,
  history: History,
  stocks: Stocks,
  funnel: Funnel,
  abcXyz: AbcXyz,
  ads: Ads,
  reviews: Reviews,
  bidder: Bidder,
  pnl: PnL,
  pricing: Pricing,
  repricer: Repricer,
  kpis: KPIs,
  watermarks: Watermarks,
  taskRuns: TaskRuns,
  adminActions: AdminActions,
  system: System,
  pim: Pim,
  taxes: Taxes,
  salesMonthly: SalesMonthly,
  integrations: Integrations,
  settings: SettingsPanel,
};

function AppInner() {
  const location = useLocation();
  const currentPath = location.pathname.replace(/^\/+/, "").split("/")[0] || "dashboard";
  const [signedIn, setSignedIn] = useState(() => Boolean(getSettings().apiKey));
  const [hasVisitedSettings, setHasVisitedSettings] = useState(() => Boolean(getSettings().apiKey) && currentPath === "settings");
  const PageComponent = PAGES[currentPath];
  const [showHelp, setShowHelp] = useHelpPreference();
  const { t } = useI18n();

  useEffect(() => {
    if (!signedIn) {
      setHasVisitedSettings(false);
    } else if (currentPath === "settings") {
      setHasVisitedSettings(true);
    }
  }, [signedIn, currentPath]);

  useEffect(() => {
    document.documentElement.dataset.theme = getTheme();
  }, []);

  useEffect(() => subscribeSettings((s) => setSignedIn(Boolean(s.apiKey))), []);

  const handleReload = useCallback(() => {
    window.location.reload();
  }, []);

  const page = signedIn ? currentPath : "login";
  const help = showHelp && (!signedIn || PageComponent) && (
    <PageHelp key={page} page={page} onHide={() => setShowHelp(false)} />
  );
  if (!signedIn) return <><Login />{help}</>;

  const isSettingsPage = currentPath === "settings";

  return (
    <Layout onReload={handleReload} onRestoreHelp={showHelp ? null : () => setShowHelp(true)}>
      <FiltersBar pageId={currentPath} />
      {!isSettingsPage && (
        <AnimatePresence mode="wait">
          <motion.div
            key={currentPath}
            data-page={currentPath}
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -12 }}
            transition={{ duration: 0.2, ease: "easeOut" }}
          >
            {PageComponent ? (
              <PageComponent />
            ) : (
              <div className="text-center py-16 text-[var(--color-on-surface-variant)]">
                <p className="text-lg font-bold">{t("common.notFound")}</p>
                <p className="text-sm mt-2">{t("common.navigateSidebar")}</p>
              </div>
            )}
          </motion.div>
        </AnimatePresence>
      )}
      {hasVisitedSettings && (
        <div
          data-page="settings"
          hidden={!isSettingsPage}
          aria-hidden={!isSettingsPage}
          className={isSettingsPage ? "" : "hidden"}
        >
          <SettingsPanel onRestoreHelp={showHelp ? null : () => setShowHelp(true)} />
        </div>
      )}
      {help}
    </Layout>
  );
}

export default function App() {
  return (
    <I18nProvider>
      <AppInner />
    </I18nProvider>
  );
}
