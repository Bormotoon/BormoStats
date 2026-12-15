import { useState, useEffect, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import { motion, AnimatePresence } from "motion/react";
import { request } from "../utils/api.js";
import { marketplaceName } from "../utils/formats.js";
import { Storefront, CaretDown, Check } from "@phosphor-icons/react";

const ALL_ACCOUNTS_VALUE = "";
const ALL_LABEL = "Все площадки";
export const ACCOUNTS_CHANGED_EVENT = "bormostats:accounts-changed";

export default function AccountSwitcher() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [accounts, setAccounts] = useState([]);
  const [open, setOpen] = useState(false);
  const ref = useRef(null);

  const currentAccountId = searchParams.get("accountId") || ALL_ACCOUNTS_VALUE;
  const currentMarketplace = searchParams.get("marketplace") || "";
  const isCurrent = (acct) => acct.account_id === currentAccountId && acct.marketplace === currentMarketplace;
  const isMpSummary = (mp) => currentMarketplace === mp && currentAccountId === ALL_ACCOUNTS_VALUE;

  useEffect(() => {
    const loadAccounts = () => {
      request("/api/v1/accounts", { admin: true })
        .then((data) => setAccounts(Array.isArray(data) ? data : []))
        .catch(() => setAccounts([]));
    };
    loadAccounts();
    window.addEventListener(ACCOUNTS_CHANGED_EVENT, loadAccounts);
    return () => window.removeEventListener(ACCOUNTS_CHANGED_EVENT, loadAccounts);
  }, []);

  useEffect(() => {
    function handleClick(e) {
      if (ref.current && !ref.current.contains(e.target)) {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", handleClick);
    return () => document.removeEventListener("mousedown", handleClick);
  }, []);

  const selectAccount = (acct) => {
    const next = new URLSearchParams(searchParams);
    if (acct) {
      next.set("accountId", acct.account_id);
      next.set("marketplace", acct.marketplace);
    } else {
      next.delete("accountId");
      next.delete("marketplace");
    }
    setSearchParams(next);
    setOpen(false);
  };

  const selectMarketplaceAll = (mp) => {
    const next = new URLSearchParams(searchParams);
    next.delete("accountId");
    next.set("marketplace", mp);
    setSearchParams(next);
    setOpen(false);
  };

  const grouped = accounts.reduce((acc, item) => {
    if (!acc[item.marketplace]) acc[item.marketplace] = [];
    acc[item.marketplace].push(item);
    return acc;
  }, {});

  const activeAccount = currentMarketplace && currentAccountId
    ? accounts.find((a) => a.marketplace === currentMarketplace && a.account_id === currentAccountId)
    : null;
  const selectedLabel = (() => {
    if (!currentMarketplace) return ALL_LABEL;
    const mpLabel = marketplaceName(currentMarketplace);
    if (!currentAccountId) {
      return (grouped[currentMarketplace]?.length || 0) > 1 ? `${mpLabel} — все` : mpLabel;
    }
    if (activeAccount?.title && activeAccount.title !== "default" && activeAccount.title !== mpLabel) {
      return activeAccount.title;
    }
    return currentAccountId === "default" ? mpLabel : `${mpLabel} (${currentAccountId})`;
  })();

  return (
    <div data-tour="account" className="relative" ref={ref}>
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-2 px-3 py-1.5 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] hover:bg-[var(--color-surface-container)] text-sm text-[var(--color-on-surface)] transition-colors active:scale-[0.96] whitespace-nowrap"
      >
        <Storefront size={16} weight="regular" />
        <span className="max-w-[210px] truncate">{selectedLabel}</span>
        <CaretDown size={12} weight="bold" className={`transition-transform ${open ? "rotate-180" : ""}`} />
      </button>

      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            initial={{ opacity: 0, y: -4, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -4, scale: 0.96 }}
            transition={{ duration: 0.15, ease: "easeOut" }}
            className="absolute right-0 mt-1 w-72 z-50 bg-white border border-[var(--color-outline-variant)] rounded-xl shadow-lg overflow-hidden"
          >
            <button
              onClick={() => selectAccount(null)}
              className={`flex items-center gap-3 w-full px-4 py-2.5 text-sm text-left hover:bg-[var(--color-surface-container)] transition-colors ${
                !currentMarketplace && currentAccountId === ALL_ACCOUNTS_VALUE ? "bg-[var(--color-primary-container)] text-[var(--color-on-primary-container)]" : "text-[var(--color-on-surface)]"
              }`}
            >
              <span className="w-5 flex justify-center">
                {!currentMarketplace && currentAccountId === ALL_ACCOUNTS_VALUE && <Check size={16} weight="bold" />}
              </span>
              <span className="font-medium">{ALL_LABEL}</span>
            </button>
            <div className="border-t border-[var(--color-outline-variant)]" />

            {Object.entries(grouped).map(([mp, mpAccounts]) => {
              const mpName = marketplaceName(mp);
              if (mpAccounts.length <= 1) {
                const acct = mpAccounts[0];
                return (
                  <button
                    key={`${acct.marketplace}-${acct.account_id}`}
                    onClick={() => selectAccount(acct)}
                    className={`flex items-center gap-3 w-full px-4 py-2.5 text-sm text-left hover:bg-[var(--color-surface-container)] transition-colors ${
                      isCurrent(acct) ? "bg-[var(--color-primary-container)] text-[var(--color-on-primary-container)]" : "text-[var(--color-on-surface)]"
                    }`}
                  >
                    <span className="w-5 flex justify-center">
                      {isCurrent(acct) && <Check size={16} weight="bold" />}
                    </span>
                    <div className="flex flex-col">
                      <span className="font-medium">{mpName}</span>
                      {acct.title && acct.title !== mpName && acct.title !== "default" && (
                        <span className="text-xs text-[var(--color-on-surface-variant)]">{acct.title}</span>
                      )}
                    </div>
                  </button>
                );
              }
              return (
                <div key={mp} className="border-b border-[var(--color-outline-variant)] last:border-b-0">
                  <button
                    onClick={() => selectMarketplaceAll(mp)}
                    className={`flex items-center gap-3 w-full px-4 py-2 text-sm text-left hover:bg-[var(--color-surface-container)] transition-colors ${
                      isMpSummary(mp) ? "bg-[var(--color-primary-container)] text-[var(--color-on-primary-container)]" : "text-[var(--color-on-surface)]"
                    }`}
                  >
                    <span className="w-5 flex justify-center">
                      {isMpSummary(mp) && <Check size={16} weight="bold" />}
                    </span>
                    <span className="font-medium">{mpName} — все ({mpAccounts.length})</span>
                  </button>
                  {mpAccounts.map((acct) => (
                    <button
                      key={`${acct.marketplace}-${acct.account_id}`}
                      onClick={() => selectAccount(acct)}
                      className={`flex items-center gap-3 w-full pl-8 pr-4 py-2 text-xs text-left hover:bg-[var(--color-surface-container)] transition-colors ${
                        isCurrent(acct) ? "bg-[var(--color-primary-container)] text-[var(--color-on-primary-container)]" : "text-[var(--color-on-surface)]"
                      }`}
                    >
                      <span className="w-4 flex justify-center">
                        {isCurrent(acct) && <Check size={14} weight="bold" />}
                      </span>
                      <div className="flex flex-col min-w-0">
                        <span className="font-medium truncate">
                          {acct.title && acct.title !== mpName ? acct.title : acct.account_id}
                        </span>
                        <span className="text-[11px] text-[var(--color-on-surface-variant)] tabular-nums">
                          {acct.account_id}
                        </span>
                      </div>
                    </button>
                  ))}
                </div>
              );
            })}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
