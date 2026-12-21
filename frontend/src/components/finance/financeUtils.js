import { downloadFile, getApiBase, getApiKey, getSettings } from "../../utils/api.js";
import { useI18n } from "../../utils/i18n.jsx";
import { marketplaceName } from "../../utils/formats.js";
import { downloadMultiSheetXlsx } from "../../utils/xlsx.js";

export function isAdminOrOwner(principal) {
  if (!principal) return false;
  if (principal.auth_method === "admin_key") return true;
  return ["owner", "admin"].includes(String(principal.role || "").toLowerCase());
}

export function isManagerOrAbove(principal) {
  if (!principal) return false;
  if (isAdminOrOwner(principal)) return true;
  return String(principal.role || "").toLowerCase() === "manager";
}

export function formatMarketplaceLabel(mp, lang = "ru") {
  const key = String(mp || "").trim().toLowerCase();
  if (!key) return lang === "en" ? "Shared / Organization" : "Общий / Организация";
  if (key === "all") return lang === "en" ? "All marketplaces" : "Все площадки";
  if (key === "unallocated") return lang === "en" ? "Unallocated" : "Не распределено";
  if (key === "ym") return lang === "en" ? "Yandex Market" : "Яндекс Маркет";
  return marketplaceName(key);
}

export function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result || "");
      const idx = result.indexOf(",");
      resolve(idx >= 0 ? result.slice(idx + 1) : result);
    };
    reader.onerror = () => reject(reader.error || new Error("Failed to read file"));
    reader.readAsDataURL(file);
  });
}

export async function triggerProtectedDownload(path, fallbackFilename, fallbackSheets = null) {
  try {
    await downloadFile(path, fallbackFilename);
    return { usedFallback: false };
  } catch (err) {
    if (fallbackSheets && Array.isArray(fallbackSheets) && fallbackSheets.length > 0) {
      downloadMultiSheetXlsx(fallbackFilename, fallbackSheets);
      return { usedFallback: true };
    }
    throw err;
  }
}

export function buildAuthHeaders() {
  const headers = {};
  const key = getApiKey();
  const org = getSettings().organizationId;
  if (key) headers["X-API-Key"] = key;
  if (org) headers["X-Organization-Id"] = org;
  return { headers, apiBase: getApiBase() };
}

const FINANCE_STRINGS = {
  ru: {
    cashflow: {
      title: "ДДС и платёжный календарь",
      tabs: {
        monthly: "ДДС по месяцам",
        ledger: "Журнал операций",
        calendar: "Платёжный календарь",
        loans: "Займы и инвестиции",
      },
      syncPayouts: "Синхронизация выплат",
      syncingPayouts: "Синхронизация…",
      exportXlsx: "Экспорт XLSX",
      exporting: "Формирование…",
      allAccounts: "Все денежные счета",
      accountsManage: "Денежные счета",
      openingCash: "Деньги на начало",
      inflows: "Поступления",
      outflows: "Расходы",
      netCashflow: "Чистый ДДС",
      closingCash: "Деньги на конец",
      reconciliationOk: "Сверка ДДС: сходится (0,00 ₽)",
      reconciliationWarn: "Сверка ДДС: проверьте остатки",
      operating: "Операционная",
      investing: "Инвестиционная",
      financing: "Финансовая",
      inflow: "Поступление (+)",
      outflow: "Списание (−)",
      importTitle: "Импорт выписки (CSV, XLSX, 1СClientBankExchange)",
      importHint: "Формат определяется автоматически. Повторные строки дедуплицируются по внешнему ключу.",
      cashGapAlert: "Обнаружен прогнозный кассовый разрыв!",
      noCashGap: "Кассовых разрывов на горизонте не обнаружено",
      repaymentTypes: {
        bullet_end: "Тело в конце срока",
        annuity: "Аннуитетный",
        differentiated: "Дифференцированный",
      },
      instrumentKinds: {
        loan: "Кредит / Заём",
        credit_line: "Кредитная линия",
        investment: "Инвестиция",
      },
    },
    balance: {
      title: "Управленческий баланс",
      asOf: "На дату",
      ebitdaMult: "Мультипликатор EBITDA",
      headcount: "Сотрудников",
      saveSnapshot: "Сохранить снимок",
      savingSnapshot: "Сохранение…",
      exportXlsx: "Экспорт XLSX",
      equity: "Собственный капитал",
      equityMom: "Рост капитала MoM",
      valuation: "Капитализация бизнеса",
      creditLoad: "Кредитная нагрузка",
      teamKpi: "Команда (прибыль и ФОТ / сотр.)",
      assets: "Активы",
      liabilitiesAndEquity: "Пассивы и капитал",
      cash: "Денежные остатки",
      receivable: "Дебиторка площадок",
      inventory: "Товарные остатки в себестоимости",
      mpWarehouse: "Склады МП",
      ownWarehouse: "Свой склад",
      inTransit: "В пути",
      loansPrincipal: "Долг по займам и кредитам",
      taxPayable: "Налоги к уплате",
      vatPayable: "НДС к уплате",
      accountsPayable: "Кредиторская задолженность",
      totalAssets: "Итого активы",
      totalLiabilities: "Итого обязательства",
      reconciliationTitle: "Сверка P&L ↔ ДДС ↔ Баланс",
      historyTitle: "История снимков баланса",
      orgLevel: "Уровень организации",
      notApplicable: "Не применимо",
    },
    supplies: {
      tabStocks: "Остатки на складах",
      tabBatches: "Партии и Landed Cost",
      cogsMethod: "Метод списания себестоимости",
      cogsMethods: {
        flat: "Flat (базовая себестоимость SKU)",
        fifo: "FIFO (по партиям с fallback)",
        weighted_avg: "Средневзвешенная (Weighted Avg)",
      },
      stages: {
        in_transit: "В пути",
        own_warehouse: "Свой склад",
        mp_warehouse: "Склад МП",
        written_off: "Списана",
      },
      syncBridge: "Синхр. с BormoSklad",
      importBatches: "Импорт партий (CSV / XLSX)",
      exportXlsx: "Экспорт XLSX",
      addBatch: "Добавить партию",
    },
  },
  en: {
    cashflow: {
      title: "Cashflow (DDS) & Payment Calendar",
      tabs: {
        monthly: "Monthly DDS",
        ledger: "Operations Ledger",
        calendar: "Payment Calendar",
        loans: "Loans & Investments",
      },
      syncPayouts: "Sync Payouts",
      syncingPayouts: "Syncing…",
      exportXlsx: "Export XLSX",
      exporting: "Building…",
      allAccounts: "All cash accounts",
      accountsManage: "Cash Accounts",
      openingCash: "Opening Cash",
      inflows: "Inflows",
      outflows: "Outflows",
      netCashflow: "Net Cashflow",
      closingCash: "Closing Cash",
      reconciliationOk: "DDS identity: balanced (0.00 ₽)",
      reconciliationWarn: "DDS identity: check balances",
      operating: "Operating",
      investing: "Investing",
      financing: "Financing",
      inflow: "Inflow (+)",
      outflow: "Outflow (−)",
      importTitle: "Import Statement (CSV, XLSX, 1CClientBankExchange)",
      importHint: "Format is detected automatically. Duplicate rows are skipped via deterministic external ref.",
      cashGapAlert: "Projected cash gap detected!",
      noCashGap: "No cash gaps projected in horizon",
      repaymentTypes: {
        bullet_end: "Bullet at maturity",
        annuity: "Annuity",
        differentiated: "Differentiated",
      },
      instrumentKinds: {
        loan: "Loan",
        credit_line: "Credit Line",
        investment: "Investment",
      },
    },
    balance: {
      title: "Management Balance Sheet",
      asOf: "As of",
      ebitdaMult: "EBITDA Multiplier",
      headcount: "Headcount",
      saveSnapshot: "Save Snapshot",
      savingSnapshot: "Saving…",
      exportXlsx: "Export XLSX",
      equity: "Owner's Equity",
      equityMom: "Equity MoM Growth",
      valuation: "Business Valuation",
      creditLoad: "Debt-to-Assets Ratio",
      teamKpi: "Team (Profit & Payroll / Employee)",
      assets: "Assets",
      liabilitiesAndEquity: "Liabilities & Equity",
      cash: "Cash & Bank Balances",
      receivable: "Marketplace Receivables",
      inventory: "Inventory at Landed Cost",
      mpWarehouse: "MP Warehouses",
      ownWarehouse: "Own Warehouse",
      inTransit: "In Transit",
      loansPrincipal: "Loans & Credit Principal",
      taxPayable: "Taxes Payable",
      vatPayable: "VAT Payable",
      accountsPayable: "Accounts Payable",
      totalAssets: "Total Assets",
      totalLiabilities: "Total Liabilities",
      reconciliationTitle: "P&L ↔ DDS ↔ Balance Reconciliation",
      historyTitle: "Balance Snapshot History",
      orgLevel: "Organization level",
      notApplicable: "Not applicable",
    },
    supplies: {
      tabStocks: "Warehouse Stocks",
      tabBatches: "Batches & Landed Cost",
      cogsMethod: "COGS Costing Method",
      cogsMethods: {
        flat: "Flat (legacy SKU cost)",
        fifo: "FIFO (batch-level with fallback)",
        weighted_avg: "Weighted Average",
      },
      stages: {
        in_transit: "In Transit",
        own_warehouse: "Own Warehouse",
        mp_warehouse: "MP Warehouse",
        written_off: "Written Off",
      },
      syncBridge: "Sync from BormoSklad",
      importBatches: "Import Batches (CSV / XLSX)",
      exportXlsx: "Export XLSX",
      addBatch: "Add Batch",
    },
  },
};

export function useFinanceStrings() {
  const { lang } = useI18n();
  return FINANCE_STRINGS[lang === "en" ? "en" : "ru"];
}
