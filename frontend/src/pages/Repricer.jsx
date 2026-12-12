import { useSearchParams } from "react-router-dom";
import { marketplaceName } from "../utils/formats.js";
import { useState, useEffect } from "react";
import { useI18n } from "../utils/i18n.jsx";
import { request, safeCall } from "../utils/api.js";
import { moneyFmt, numberFmt, percentFmt } from "../utils/formats.js";
import { Spinner } from "../components/StatusChip.jsx";
import DataTable from "../components/DataTable.jsx";
import { ActionLog, DryRunToggle } from "../components/RuleControls.jsx";
import { motion } from "motion/react";
import { Tag, Plus, Trash } from "@phosphor-icons/react";

const RULE_MODES = {
  buyer_price: "держит цену для покупателя",
  seller_price: "держит цену со скидкой продавца",
  margin: "по марже от безубыточности",
};
// what a buyer-price rule does while the card has too few sales to measure the discount
const FALLBACK_NOTES = {
  account_median: "без продаж — по медиане кабинета",
  seller_price: "пока скидка не измерена — как цена продавца",
};

export default function Repricer() {
  const { t } = useI18n();
  const [searchParams] = useSearchParams();
  const marketplace = searchParams.get("marketplace") || "";
  const accountId = searchParams.get("accountId") || "";
  const [rules, setRules] = useState([]);
  const [breakeven, setBreakeven] = useState([]);
  const [loading, setLoading] = useState(true);
  const [tab, setTab] = useState("rules");
  const [error, setError] = useState("");

  useEffect(() => {
    setLoading(true);
    Promise.all([
      safeCall(() => request("/api/v1/repricer/rules", { admin: true, query: { marketplace, account_id: accountId } })),
      safeCall(() => request("/api/v1/repricer/breakeven", { admin: true, query: { marketplace, account_id: accountId } })),
    ]).then(([rRes, bRes]) => {
      setRules(rRes.ok ? rRes.data : []);
      setBreakeven(bRes.ok ? bRes.data : []);
      setLoading(false);
    });
  }, [marketplace, accountId]);

  const deleteRule = async (ruleId) => {
    const res = await safeCall(() =>
      request(`/api/v1/repricer/rules/${ruleId}`, { method: "DELETE", admin: true })
    );
    if (res.ok) {
      setRules((prev) => prev.filter((r) => r.rule_id !== ruleId));
    }
  };

  const setDryRun = async (rule, dryRun) => {
    const res = await safeCall(() =>
      request(`/api/v1/repricer/rules/${rule.rule_id}`, {
        method: "PATCH",
        admin: true,
        body: { dry_run: dryRun },
      })
    );
    if (res.ok) {
      setRules((prev) => prev.map((r) => (r.rule_id === rule.rule_id ? res.data : r)));
    }
    setError(res.ok ? "" : res.error);
  };

  if (loading) return <Spinner />;

  return (
    <div className="space-y-4">
      {error && <div role="alert" className="md3-card-elevated p-3 border-l-4 border-red-500 text-sm text-red-700">{error}</div>}
      <div data-tour="tabs" className="flex gap-2 border-b border-[var(--color-outline-variant)]">
        <button
          onClick={() => setTab("rules")}
          className={`px-4 py-2 text-sm font-semibold border-b-2 transition-colors ${
            tab === "rules"
              ? "border-[var(--color-primary)] text-[var(--color-primary)]"
              : "border-transparent text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
          }`}
        >
          Правила
        </button>
        <button
          onClick={() => setTab("breakeven")}
          className={`px-4 py-2 text-sm font-semibold border-b-2 transition-colors ${
            tab === "breakeven"
              ? "border-[var(--color-primary)] text-[var(--color-primary)]"
              : "border-transparent text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
          }`}
        >
          Break-even анализ
        </button>
      </div>

      {tab === "rules" && (
        <div className="space-y-3">
          {rules.length === 0 && (
            <div className="text-center py-12 text-[var(--color-on-surface-variant)]">
              <Tag size={40} className="mx-auto mb-3 opacity-40" />
              <p className="font-semibold">Нет правил ценообразования</p>
              <p className="text-sm mt-1">Задайте желаемую цену на странице «Цены»</p>
            </div>
          )}
          {rules.map((rule) => (
            <motion.div key={rule.rule_id} layout className="md3-card-elevated p-4">
              <div data-tour="rule" className="flex items-start justify-between">
                <div>
                  <h3 className="font-semibold text-sm">
                    {marketplaceName(rule.marketplace)} — {rule.product_id}
                  </h3>
                  <p className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
                    {rule.account_id} · {RULE_MODES[rule.mode] || rule.mode}
                    {rule.mode === "buyer_price" && FALLBACK_NOTES[rule.no_discount_fallback] && ` · ${FALLBACK_NOTES[rule.no_discount_fallback]}`}
                    {rule.target_price > 0 && <> · цель {moneyFmt(rule.target_price)}, шаг до {numberFmt(rule.max_step_pct)}%</>}
                  </p>
                </div>
                <div className="flex items-center gap-3">
                  <span className={`px-2 py-0.5 rounded-full text-xs font-semibold ${
                    rule.is_active
                      ? "bg-green-100 text-green-700"
                      : "bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)]"
                  }`}>
                    {rule.is_active ? "Active" : "Inactive"}
                  </span>
                  <button
                    onClick={() => deleteRule(rule.rule_id)}
                    className="p-1.5 rounded-lg hover:bg-red-50 text-red-500 transition-colors"
                  >
                    <Trash size={14} />
                  </button>
                </div>
              </div>
              <div data-tour="bounds" className="grid grid-cols-3 gap-4 mt-3 text-sm">
                <div>
                  <span className="text-xs text-[var(--color-on-surface-variant)]">Min price</span>
                  <p className="font-mono font-semibold">{moneyFmt(rule.min_price)}</p>
                </div>
                <div>
                  <span className="text-xs text-[var(--color-on-surface-variant)]">Max price</span>
                  <p className="font-mono font-semibold">{moneyFmt(rule.max_price)}</p>
                </div>
                <div>
                  <span className="text-xs text-[var(--color-on-surface-variant)]">Target margin</span>
                  <p className="font-mono font-semibold">{percentFmt(rule.target_margin_percent / 100)}</p>
                </div>
              </div>
              <div className="mt-3">
                <DryRunToggle rule={rule} onChange={(v) => setDryRun(rule, v)} />
              </div>
            </motion.div>
          ))}
          <ActionLog source="repricer" />
        </div>
      )}

      {tab === "breakeven" && (
        <section data-tour="breakeven" className="md3-card-elevated p-4">
          <DataTable
            rows={breakeven}
            preferredColumns={["marketplace", "account_id", "offer_id", "product_id", "current_price", "cost_price", "breakeven_price", "commission_pct", "logistics_rub"]}
          />
        </section>
      )}
    </div>
  );
}
