import { useCallback, useEffect, useMemo, useState } from "react";
import { Brain, CaretDown, MagnifyingGlass } from "@phosphor-icons/react";
import { request, safeCall } from "../../utils/api.js";
import { marketplaceName, nullableMoneyFmt, nullableNumberFmt } from "../../utils/formats.js";
import { useI18n } from "../../utils/i18n.jsx";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";

const ACTION_VARIANT = {
  set_bid: "info",
  standby: "warning",
  pause: "error",
  resume: "success",
  exclude_phrase: "error",
  noop: "default",
};

export default function DecisionTimeline({
  marketplace = "",
  accountId = "",
}) {
  const { lang, t } = useI18n();
  const ru = lang === "ru";

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [items, setItems] = useState([]);
  const [actionFilter, setActionFilter] = useState("");
  const [search, setSearch] = useState("");
  const [expandedId, setExpandedId] = useState("");

  const mpParam = marketplace || "all";

  const loadDecisions = useCallback(async () => {
    setLoading(true);
    setError("");
    const res = await safeCall(() =>
      request("/api/v1/bidder/decisions", {
        query: {
          marketplace: mpParam,
          account_id: accountId || undefined,
          action_type: actionFilter || undefined,
          limit: 100,
        },
      }),
    );
    if (!res.ok) {
      setError(res.error);
      setItems([]);
    } else {
      const data = res.data;
      setItems(Array.isArray(data) ? data : Array.isArray(data?.items) ? data.items : []);
    }
    setLoading(false);
  }, [mpParam, accountId, actionFilter]);

  useEffect(() => {
    loadDecisions();
  }, [loadDecisions]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return items;
    return items.filter((d) =>
      [d.campaign_id, d.product_id, d.reason_code, d.reason_human, d.strategy]
        .some((v) => String(v || "").toLowerCase().includes(q)),
    );
  }, [items, search]);

  const formatBidValue = (mp, val) => {
    if (val === null || val === undefined) return "—";
    return mp === "ym" ? `${Number(val).toFixed(2)} %` : nullableMoneyFmt(val);
  };

  if (loading) return <Spinner />;

  return (
    <section data-testid="decision-timeline" className="md3-card-elevated p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Brain size={16} className="text-[var(--color-primary)]" aria-hidden="true" />
          <div>
            <h3 className="text-sm font-bold text-[var(--color-on-surface)]">
              {t("bidder.labels.decisionsTitle")}
            </h3>
            <p className="text-xs text-[var(--color-on-surface-variant)]">
              {ru
                ? "Объяснимый журнал решений: окна прогноза, CTR/CR, resolve CPO и сработавшие предохранители"
                : "Explainable decision audit trail: forecast windows, CTR/CR, resolve CPO, and active guards"}
            </p>
          </div>
        </div>
      </div>

      {error && (
        <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-3 text-xs text-[var(--color-error)]">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
        <label className="relative flex items-center">
          <MagnifyingGlass size={14} className="absolute left-2.5 text-[var(--color-on-surface-variant)]" aria-hidden="true" />
          <input
            type="text"
            placeholder={ru ? "Поиск по кампании, SKU или причине" : "Search campaign, SKU, or reason"}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="w-full pl-8 pr-2.5 py-1.5 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] text-xs text-[var(--color-on-surface)]"
          />
        </label>

        <select
          aria-label={ru ? "Фильтр по действию" : "Action filter"}
          value={actionFilter}
          onChange={(e) => setActionFilter(e.target.value)}
          className="px-2.5 py-1.5 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] text-xs text-[var(--color-on-surface)]"
        >
          <option value="">{ru ? "Все действия" : "All actions"}</option>
          <option value="set_bid">set_bid</option>
          <option value="standby">standby</option>
          <option value="pause">pause</option>
          <option value="resume">resume</option>
          <option value="exclude_phrase">exclude_phrase</option>
          <option value="noop">noop</option>
        </select>
      </div>

      {filtered.length === 0 ? (
        <EmptyState message={ru ? "Решения автобиддера пока не зафиксированы" : "No bidder decisions recorded yet"} />
      ) : (
        <div className="space-y-2">
          {filtered.map((d) => {
            const isExpanded = expandedId === d.decision_id;
            let snapshot = null;
            const rawSnap = d.metrics_snapshot ?? d.metrics_snapshot_json;
            if (rawSnap) {
              try {
                snapshot = typeof rawSnap === "string" ? JSON.parse(rawSnap) : rawSnap;
                if (snapshot && typeof snapshot === "object" && Object.keys(snapshot).length === 0) {
                  snapshot = null;
                }
              } catch {
                snapshot = null;
              }
            }

            return (
              <article
                key={d.decision_id}
                className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3 space-y-1.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge variant="default">{marketplaceName(d.marketplace)}</Badge>
                    <Badge variant={ACTION_VARIANT[d.action_type] || "default"}>{d.action_type}</Badge>
                    <Badge variant="default">{d.strategy}</Badge>
                    <Badge variant={d.dry_run ? "info" : "warning"}>
                      {d.dry_run ? "dry-run" : "live"}
                    </Badge>
                    {d.maturity_tier && <Badge variant="default">{d.maturity_tier}</Badge>}
                    <span className="font-mono text-xs text-[var(--color-on-surface-variant)]">
                      {d.campaign_id}{d.product_id ? ` · ${d.product_id}` : ""}
                    </span>
                  </div>
                  <span className="text-[11px] font-mono text-[var(--color-on-surface-variant)] tabular-nums">
                    {d.created_at ? new Date(d.created_at).toLocaleString() : ""}
                  </span>
                </div>

                <p className="text-xs font-medium text-[var(--color-on-surface)]">
                  {d.reason_human || d.reason_code}
                </p>

                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--color-on-surface-variant)] tabular-nums">
                  <div className="flex flex-wrap gap-3">
                    <span>
                      {ru ? "Ставка:" : "Bid:"}{" "}
                      <strong className="font-mono text-[var(--color-on-surface)]">
                        {formatBidValue(d.marketplace, d.before_bid)} → {formatBidValue(d.marketplace, d.after_bid)}
                      </strong>
                    </span>
                    {d.resolve_cpo_rub !== null && d.resolve_cpo_rub !== undefined && (
                      <span>Resolve CPO: <strong className="font-mono">{nullableMoneyFmt(d.resolve_cpo_rub)}</strong></span>
                    )}
                    {d.estimated_ctr !== null && d.estimated_ctr !== undefined && (
                      <span>CTR: <strong className="font-mono">{nullableNumberFmt(d.estimated_ctr * 100, 2)}%</strong></span>
                    )}
                    {d.estimated_cr !== null && d.estimated_cr !== undefined && (
                      <span>CR: <strong className="font-mono">{nullableNumberFmt(d.estimated_cr * 100, 2)}%</strong></span>
                    )}
                    {d.window_days_used > 0 && (
                      <span>{ru ? "Окно:" : "Window:"} <strong className="font-mono">{d.window_days_used}d</strong></span>
                    )}
                    <span>{ru ? "Статус:" : "Status:"} <strong className="font-mono">{d.status}</strong></span>
                  </div>

                  {snapshot && (
                    <button
                      type="button"
                      onClick={() => setExpandedId(isExpanded ? "" : d.decision_id)}
                      className="inline-flex items-center gap-1 text-[var(--color-primary)] hover:underline"
                    >
                      <span>{ru ? "Снимок метрик" : "Metrics snapshot"}</span>
                      <CaretDown size={12} className={`transition-transform ${isExpanded ? "rotate-180" : ""}`} />
                    </button>
                  )}
                </div>

                {isExpanded && snapshot && (
                  <pre className="mt-2 p-2.5 rounded-lg bg-[var(--color-surface)] border border-[var(--color-outline-variant)] text-[11px] font-mono overflow-x-auto text-[var(--color-on-surface)]">
                    {JSON.stringify(snapshot, null, 2)}
                  </pre>
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
