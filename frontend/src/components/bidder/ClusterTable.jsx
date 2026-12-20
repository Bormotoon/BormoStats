import { useCallback, useEffect, useMemo, useState } from "react";
import { Prohibit, CheckCircle, ArrowCounterClockwise, MagnifyingGlass } from "@phosphor-icons/react";
import { request, safeCall } from "../../utils/api.js";
import { marketplaceName, moneyFmt, nullableMoneyFmt, nullableNumberFmt, numberFmt } from "../../utils/formats.js";
import { useI18n } from "../../utils/i18n.jsx";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";

const TIER_VARIANT = {
  FULL: "success",
  PFO: "warning",
  GAP: "default",
};

export default function ClusterTable({
  marketplace = "",
  accountId = "",
  rules = [],
  campaigns = [],
  canEdit = false,
}) {
  const { lang, t } = useI18n();
  const ru = lang === "ru";

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [applicable, setApplicable] = useState(true);
  const [reason, setReason] = useState("");
  const [items, setItems] = useState([]);
  const [search, setSearch] = useState("");
  const [tierFilter, setTierFilter] = useState("");
  const [campaignFilter, setCampaignFilter] = useState("");
  const [immediate, setImmediate] = useState(false);
  const [busyId, setBusyId] = useState("");

  const mpParam = marketplace || "all";

  const loadClusters = useCallback(async () => {
    setLoading(true);
    setError("");
    const res = await safeCall(() =>
      request("/api/v1/bidder/clusters", {
        query: {
          marketplace: mpParam,
          account_id: accountId || undefined,
          campaign_id: campaignFilter || undefined,
        },
      }),
    );
    if (!res.ok) {
      setError(res.error);
      setItems([]);
      setLoading(false);
      return;
    }
    const payload = res.data;
    if (Array.isArray(payload)) {
      setApplicable(true);
      setReason("");
      setItems(payload);
    } else {
      setApplicable(payload?.applicable !== false);
      setReason(payload?.reason || "");
      setItems(Array.isArray(payload?.items) ? payload.items : []);
    }
    setLoading(false);
  }, [mpParam, accountId, campaignFilter]);

  useEffect(() => {
    loadClusters();
  }, [loadClusters]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return items.filter((row) => {
      if (tierFilter && row.maturity_tier !== tierFilter) return false;
      if (q) {
        const hay = `${row.norm_query || ""} ${row.cluster_id || ""} ${row.campaign_id || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [items, search, tierFilter]);

  const handleAction = async (row, action) => {
    if (!canEdit) return;
    const key = `${row.cluster_id}:${row.campaign_id}:${action}`;
    setBusyId(key);
    setError("");
    setNotice("");
    const matchingRule = rules.find(
      (r) =>
        r.marketplace === row.marketplace &&
        r.account_id === row.account_id &&
        r.campaign_id === row.campaign_id,
    );
    const res = await safeCall(() =>
      request(`/api/v1/bidder/clusters/${encodeURIComponent(row.cluster_id)}/exclude`, {
        method: "POST",
        admin: true,
        body: {
          marketplace: row.marketplace,
          account_id: row.account_id || "default",
          campaign_id: row.campaign_id,
          norm_query: row.norm_query || row.cluster_id,
          action,
          rule_id: matchingRule?.rule_id || null,
          immediate,
        },
      }),
    );
    setBusyId("");
    if (!res.ok) {
      setError(res.error);
      return;
    }
    const resp = res.data || {};
    if (resp.status === "unsupported") {
      setNotice(resp.reason || t("bidder.labels.notApplicable"));
      return;
    }
    setNotice(
      resp.status === "queued"
        ? ru
          ? `Фраза «${row.norm_query}» поставлена в очередь (${action})`
          : `Phrase "${row.norm_query}" queued (${action})`
        : ru
          ? `Действие «${action}» применено к «${row.norm_query}»`
          : `Action "${action}" applied to "${row.norm_query}"`,
    );
    await loadClusters();
  };

  if (loading) return <Spinner />;

  return (
    <section data-testid="cluster-table" className="space-y-3">
      {error && (
        <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-3 text-xs text-[var(--color-error)]">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-xl border border-[var(--color-primary)]/30 bg-[var(--color-primary-container)]/50 p-3 text-xs text-[var(--color-on-surface)]">
          {notice}
        </div>
      )}

      {!applicable ? (
        <div className="md3-card-elevated p-6 text-center space-y-2">
          <Badge variant="default">{t("bidder.labels.notApplicable")}</Badge>
          <p className="text-sm font-semibold text-[var(--color-on-surface)]">
            {reason || (ru ? "Поисковые кластеры не применимы для данной площадки" : "Search clusters are not applicable for this marketplace")}
          </p>
        </div>
      ) : (
        <div className="md3-card-elevated p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 className="text-sm font-bold text-[var(--color-on-surface)]">
                {t("bidder.labels.clustersTitle")}
              </h3>
              <p className="text-xs text-[var(--color-on-surface-variant)]">
                {ru
                  ? "Классификация зрелости FULL / PFO / GAP, воронка кластера и управление минус-фразами"
                  : "FULL / PFO / GAP maturity tiers, cluster funnel, and negative phrase controls"}
              </p>
            </div>

            {canEdit && (
              <label className="inline-flex items-center gap-2 text-xs font-medium text-[var(--color-on-surface)] cursor-pointer">
                <input
                  type="checkbox"
                  checked={immediate}
                  onChange={(e) => setImmediate(e.target.checked)}
                />
                <span>{ru ? "Применять немедленно (live)" : "Apply immediately (live)"}</span>
              </label>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
            <label className="relative flex items-center">
              <MagnifyingGlass size={14} className="absolute left-2.5 text-[var(--color-on-surface-variant)]" aria-hidden="true" />
              <input
                type="text"
                placeholder={ru ? "Поиск по фразе или кампании" : "Search phrase or campaign"}
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="w-full pl-8 pr-2.5 py-1.5 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] text-xs text-[var(--color-on-surface)]"
              />
            </label>

            <select
              aria-label={ru ? "Фильтр по тиру" : "Tier filter"}
              value={tierFilter}
              onChange={(e) => setTierFilter(e.target.value)}
              className="px-2.5 py-1.5 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] text-xs text-[var(--color-on-surface)]"
            >
              <option value="">{ru ? "Все тиры (FULL/PFO/GAP)" : "All tiers"}</option>
              <option value="FULL">FULL</option>
              <option value="PFO">PFO</option>
              <option value="GAP">GAP</option>
            </select>

            <select
              aria-label={ru ? "Фильтр по кампании" : "Campaign filter"}
              value={campaignFilter}
              onChange={(e) => setCampaignFilter(e.target.value)}
              className="px-2.5 py-1.5 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] text-xs text-[var(--color-on-surface)]"
            >
              <option value="">{ru ? "Все кампании" : "All campaigns"}</option>
              {campaigns.map((c) => (
                <option key={`${c.marketplace}:${c.account_id}:${c.campaign_id}`} value={c.campaign_id}>
                  {c.title || c.campaign_id}
                </option>
              ))}
            </select>
          </div>

          {filtered.length === 0 ? (
            <EmptyState message={ru ? "Поисковые кластеры не найдены" : "No search clusters found"} />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-left text-[var(--color-on-surface-variant)] border-b border-[var(--color-outline-variant)]">
                    <th className="py-2 pr-3">{ru ? "Фраза / Кластер" : "Phrase / Cluster"}</th>
                    <th className="py-2 pr-3">{ru ? "Площадка" : "MP"}</th>
                    <th className="py-2 pr-3">{ru ? "Тир" : "Tier"}</th>
                    <th className="py-2 pr-3 text-right">{ru ? "Показы" : "Impr."}</th>
                    <th className="py-2 pr-3 text-right">{ru ? "Клики" : "Clicks"}</th>
                    <th className="py-2 pr-3 text-right">{ru ? "Корзины" : "Carts"}</th>
                    <th className="py-2 pr-3 text-right">{ru ? "Заказы" : "Orders"}</th>
                    <th className="py-2 pr-3 text-right">CTR</th>
                    <th className="py-2 pr-3 text-right">CR</th>
                    <th className="py-2 pr-3 text-right">CPO</th>
                    <th className="py-2 pr-3 text-right">{ru ? "Расход" : "Spend"}</th>
                    <th className="py-2 pr-3 text-right">{ru ? "Поз." : "Pos."}</th>
                    <th className="py-2 pr-3">{ru ? "Статус" : "Status"}</th>
                    {canEdit && <th className="py-2 text-right">{ru ? "Действия" : "Actions"}</th>}
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((row) => {
                    const excluded = row.status === "excluded";
                    return (
                      <tr
                        key={`${row.marketplace}:${row.account_id}:${row.campaign_id}:${row.cluster_id}`}
                        className="border-t border-[var(--color-outline-variant)] hover:bg-[var(--color-surface-container-low)]/60"
                      >
                        <td className="py-2 pr-3">
                          <div className="font-semibold text-[var(--color-on-surface)]">{row.norm_query || row.cluster_id}</div>
                          <div className="text-[11px] font-mono text-[var(--color-on-surface-variant)]">
                            {row.campaign_id} · {row.cluster_id}
                          </div>
                        </td>
                        <td className="py-2 pr-3 whitespace-nowrap">
                          <Badge variant="default">{marketplaceName(row.marketplace)}</Badge>
                        </td>
                        <td className="py-2 pr-3">
                          <Badge variant={TIER_VARIANT[row.maturity_tier] || "default"}>
                            {row.maturity_tier || "GAP"}
                          </Badge>
                        </td>
                        <td className="py-2 pr-3 text-right tabular-nums">{numberFmt(row.impressions)}</td>
                        <td className="py-2 pr-3 text-right tabular-nums">{numberFmt(row.clicks)}</td>
                        <td className="py-2 pr-3 text-right tabular-nums">{numberFmt(row.adds_to_cart)}</td>
                        <td className="py-2 pr-3 text-right tabular-nums font-semibold">{numberFmt(row.orders)}</td>
                        <td className="py-2 pr-3 text-right tabular-nums">{nullableNumberFmt(row.ctr_pct, 2)}%</td>
                        <td className="py-2 pr-3 text-right tabular-nums">{nullableNumberFmt(row.cr_pct, 2)}%</td>
                        <td className="py-2 pr-3 text-right tabular-nums">{nullableMoneyFmt(row.cpo_rub)}</td>
                        <td className="py-2 pr-3 text-right tabular-nums">{moneyFmt(row.cost_rub)}</td>
                        <td className="py-2 pr-3 text-right tabular-nums">{nullableNumberFmt(row.avg_pos, 1)}</td>
                        <td className="py-2 pr-3">
                          <Badge variant={excluded ? "error" : "success"}>
                            {excluded ? (ru ? "Исключён" : "Excluded") : (ru ? "Активен" : "Active")}
                          </Badge>
                        </td>
                        {canEdit && (
                          <td className="py-2 text-right whitespace-nowrap">
                            <div className="inline-flex items-center gap-1">
                              {!excluded ? (
                                <button
                                  type="button"
                                  disabled={Boolean(busyId)}
                                  onClick={() => handleAction(row, "exclude")}
                                  title={ru ? "Исключить фразу" : "Exclude phrase"}
                                  className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-[var(--color-error)]/40 text-[var(--color-error)] hover:bg-[var(--color-error-container)]/40 active:scale-[0.96] transition-transform disabled:opacity-50"
                                >
                                  <Prohibit size={13} aria-hidden="true" />
                                  <span>{ru ? "Исключить" : "Exclude"}</span>
                                </button>
                              ) : (
                                <button
                                  type="button"
                                  disabled={Boolean(busyId)}
                                  onClick={() => handleAction(row, "restore")}
                                  title={ru ? "Восстановить фразу" : "Restore phrase"}
                                  className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-[var(--color-success)]/40 text-[var(--color-success)] hover:bg-[var(--color-success-container)]/40 active:scale-[0.96] transition-transform disabled:opacity-50"
                                >
                                  <ArrowCounterClockwise size={13} aria-hidden="true" />
                                  <span>{ru ? "Восстановить" : "Restore"}</span>
                                </button>
                              )}
                              <button
                                type="button"
                                disabled={Boolean(busyId)}
                                onClick={() => handleAction(row, "whitelist")}
                                title={ru ? "Добавить в белый список" : "Add to whitelist"}
                                className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-[var(--color-outline-variant)] text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform disabled:opacity-50"
                              >
                                <CheckCircle size={13} aria-hidden="true" />
                                <span>{ru ? "В белый список" : "Whitelist"}</span>
                              </button>
                            </div>
                          </td>
                        )}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
