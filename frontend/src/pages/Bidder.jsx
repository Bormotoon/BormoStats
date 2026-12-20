import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { motion } from "motion/react";
import {
  Megaphone,
  Sliders,
  FloppyDisk,
  Trash,
  Play,
  ArrowCounterClockwise,
  WarningCircle,
  Brain,
  MagnifyingGlass,
  Sparkle,
} from "@phosphor-icons/react";
import { useI18n } from "../utils/i18n.jsx";
import { getCurrentPrincipal, request, safeCall } from "../utils/api.js";
import { marketplaceName, moneyFmt, nullableMoneyFmt, nullableNumberFmt } from "../utils/formats.js";
import { Badge, Spinner } from "../components/StatusChip.jsx";
import { ActionLog, CommitRange, DryRunToggle } from "../components/RuleControls.jsx";
import StrategySelector, { buildProDraft } from "../components/bidder/StrategySelector.jsx";
import ScheduleGrid7x24 from "../components/bidder/ScheduleGrid7x24.jsx";
import ClusterTable from "../components/bidder/ClusterTable.jsx";
import DecisionTimeline from "../components/bidder/DecisionTimeline.jsx";
import AbHoldBadge from "../components/bidder/AbHoldBadge.jsx";

export default function Bidder() {
  const { lang, t } = useI18n();
  const ru = lang === "ru";
  const [searchParams] = useSearchParams();
  const marketplace = searchParams.get("marketplace") || "";
  const accountId = searchParams.get("accountId") || "";

  const [mode, setMode] = useState("simple"); // "simple" | "pro"
  const [activeTab, setActiveTab] = useState("rules"); // "rules" | "clusters" | "decisions"
  const [principal, setPrincipal] = useState(null);
  const [campaigns, setCampaigns] = useState([]);
  const [rules, setRules] = useState([]);
  const [activeNotes, setActiveNotes] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState({});
  const [simulating, setSimulating] = useState({});
  const [simResults, setSimResults] = useState({});
  const [proDrafts, setProDrafts] = useState({});
  const [accountFilter, setAccountFilter] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [bodySku, setBodySku] = useState({});

  const campaignKey = (campaign) => `${campaign.marketplace}:${campaign.account_id}:${campaign.campaign_id}`;

  const getRuleForCampaign = useCallback(
    (campaign) =>
      rules.find(
        (r) =>
          r.marketplace === campaign.marketplace &&
          r.account_id === campaign.account_id &&
          r.campaign_id === campaign.campaign_id,
      ),
    [rules],
  );

  const loadData = useCallback(async (signal) => {
    setLoading(true);
    setError("");
    setNotice("");
    const mpQuery = marketplace || undefined;
    const aidQuery = accountId || undefined;
    const [pRes, cRes, rRes, nRes] = await Promise.all([
      safeCall(() => getCurrentPrincipal()),
      safeCall(() =>
        request("/api/v1/bidder/campaigns", {
          admin: true,
          signal,
          query: { marketplace: mpQuery, account_id: aidQuery },
        }),
      ),
      safeCall(() =>
        request("/api/v1/bidder/rules", {
          admin: true,
          signal,
          query: { marketplace: mpQuery, account_id: aidQuery },
        }),
      ),
      safeCall(() =>
        request("/api/v1/notes", {
          signal,
          query: { status: "active", marketplace: marketplace || "all", account_id: aidQuery },
        }),
      ),
    ]);
    if (signal?.aborted) return;
    if (pRes.ok) setPrincipal(pRes.data);
    setCampaigns(cRes.ok && Array.isArray(cRes.data) ? cRes.data : []);
    setRules(rRes.ok && Array.isArray(rRes.data) ? rRes.data : []);
    setActiveNotes(nRes.ok && Array.isArray(nRes.data) ? nRes.data : []);
    if (!cRes.ok) setError(cRes.error);
    else if (!rRes.ok) setError(rRes.error);
    setLoading(false);
  }, [marketplace, accountId]);

  useEffect(() => {
    const controller = new AbortController();
    loadData(controller.signal);
    return () => controller.abort();
  }, [loadData]);

  // Keep Pro drafts initialized whenever campaigns or rules update
  useEffect(() => {
    setProDrafts((prev) => {
      const next = { ...prev };
      for (const c of campaigns) {
        const key = campaignKey(c);
        const rule = getRuleForCampaign(c);
        next[key] = buildProDraft(c, rule);
      }
      return next;
    });
  }, [campaigns, rules, getRuleForCampaign]);

  const roleLower = String(principal?.role || "").toLowerCase();
  const isAdminKey = principal?.auth_method === "admin_key";
  const isViewer = Boolean(principal && !isAdminKey && roleLower === "viewer");
  const canSimulate = !principal || isAdminKey || ["manager", "admin", "owner"].includes(roleLower);
  const canMutate = !principal || isAdminKey || ["admin", "owner"].includes(roleLower);

  const upsertRule = async (campaign, field, value) => {
    if (!canMutate) return;
    const existing = getRuleForCampaign(campaign);
    const key = campaignKey(campaign);
    const skuInput = bodySku[key]?.trim() || "";
    if (campaign.marketplace === "ym" && !existing && !skuInput) {
      setError(ru ? "Укажите SKU продавца для правила Яндекс Маркета" : "Enter seller SKU for Yandex Market rule");
      return;
    }

    const defaultBidMode =
      campaign.marketplace === "ym"
        ? "boost_pct"
        : campaign.marketplace === "ozon"
          ? (campaign.current_cpc != null ? "cpc" : "cpm")
          : "cpm";

    const body = {
      campaign_id: campaign.campaign_id,
      marketplace: campaign.marketplace,
      account_id: campaign.account_id,
      strategy: existing?.strategy || "fixed_cpm",
      bid_mode: existing?.bid_mode || defaultBidMode,
      target_cpm: existing?.target_cpm ?? (campaign.marketplace === "ym" ? 0.5 : 0),
      max_cpm: existing?.max_cpm ?? 0,
      target_position: campaign.marketplace === "ym" ? 0 : (existing?.target_position || 0),
      product_id: existing?.product_id || skuInput || (campaign.marketplace === "wb" ? "" : ""),
      placement: campaign.marketplace === "ym" ? "combined" : (existing?.placement || "combined"),
      dry_run: existing?.dry_run ?? true,
      [field]: value,
    };

    setSaving((s) => ({ ...s, [key]: true }));
    setNotice("");

    if (existing) {
      const res = await safeCall(() =>
        request(`/api/v1/bidder/rules/${existing.rule_id}`, {
          method: "PATCH",
          admin: true,
          body: { [field]: value },
        }),
      );
      if (res.ok) {
        setRules((prev) => prev.map((r) => (r.rule_id === existing.rule_id ? res.data : r)));
      }
      setError(res.ok ? "" : res.error);
    } else {
      const res = await safeCall(() =>
        request("/api/v1/bidder/rules", {
          method: "POST",
          admin: true,
          body,
        }),
      );
      if (res.ok) {
        setRules((prev) => [...prev, res.data]);
      }
      setError(res.ok ? "" : res.error);
    }

    setSaving((s) => ({ ...s, [key]: false }));
  };

  const saveProDraft = async (campaign, draft) => {
    if (!canMutate) return;
    const key = campaignKey(campaign);
    const existing = getRuleForCampaign(campaign);
    const skuInput = (bodySku[key] ?? draft.product_id ?? "").trim();
    if (campaign.marketplace === "ym" && !existing && !skuInput) {
      setError(ru ? "Укажите SKU продавца для правила Яндекс Маркета" : "Enter seller SKU for Yandex Market rule");
      return;
    }

    const isYm = campaign.marketplace === "ym";
    const proFields = {
      strategy: isYm && ["target_position", "position_range", "beat_competitor"].includes(draft.strategy)
        ? "fixed_cpm"
        : draft.strategy,
      bid_mode: isYm ? "boost_pct" : draft.bid_mode,
      placement: isYm ? "combined" : draft.placement,
      target_cpm: isYm
        ? Math.max(0.5, Math.min(99.99, Number(draft.target_cpm || 0.5)))
        : Number(draft.target_cpm || 0),
      max_cpm: Number(draft.max_cpm || 0),
      min_bid: Number(draft.min_bid || 0),
      max_bid: Number(draft.max_bid || 0),
      standby_bid: Number(draft.standby_bid || 0),
      step_bid: Number(draft.step_bid || 0),
      max_step_pct: Number(draft.max_step_pct || 20),
      target_drr_pct: Number(draft.target_drr_pct || 0),
      max_drr_pct: Number(draft.max_drr_pct || 0),
      target_cpo_rub: Number(draft.target_cpo_rub || 0),
      max_cpo_rub: Number(draft.max_cpo_rub || 0),
      target_position: isYm ? 0 : Math.round(Number(draft.target_position || 0)),
      target_pos_min: isYm ? 0 : Math.round(Number(draft.target_pos_min || 0)),
      target_pos_max: isYm ? 0 : Math.round(Number(draft.target_pos_max || 0)),
      competitor_product_id: isYm ? "" : String(draft.competitor_product_id || ""),
      organic_top_guard_pos: Math.round(Number(draft.organic_top_guard_pos || 0)),
      min_stock_days_guard: Number(draft.min_stock_days_guard || 0),
      use_rnp_plan_pacing: Boolean(draft.use_rnp_plan_pacing),
      ab_hold_note_id: String(draft.ab_hold_note_id || ""),
      schedule: draft.schedule || {},
      auto_minus_config: draft.auto_minus_config || {},
    };

    setSaving((s) => ({ ...s, [key]: true }));
    setError("");
    setNotice("");

    let res;
    if (existing) {
      res = await safeCall(() =>
        request(`/api/v1/bidder/rules/${existing.rule_id}`, {
          method: "PATCH",
          admin: true,
          body: proFields,
        }),
      );
      if (res.ok) {
        setRules((prev) => prev.map((r) => (r.rule_id === existing.rule_id ? res.data : r)));
        setNotice(ru ? `Стратегия кампании «${campaign.title || campaign.campaign_id}» сохранена` : "Strategy saved");
      }
    } else {
      const targetCpm = isYm
        ? Math.max(0.5, Math.min(99.99, Number(draft.target_cpm || draft.min_bid || 0.5)))
        : Number(draft.target_cpm || draft.min_bid || 0);
      res = await safeCall(() =>
        request("/api/v1/bidder/rules", {
          method: "POST",
          admin: true,
          body: {
            campaign_id: campaign.campaign_id,
            marketplace: campaign.marketplace,
            account_id: campaign.account_id,
            product_id: skuInput,
            target_cpm: targetCpm,
            max_cpm: Number(draft.max_cpm || draft.max_bid || 0),
            dry_run: true,
            ...proFields,
          },
        }),
      );
      if (res.ok) {
        setRules((prev) => [...prev, res.data]);
        setNotice(ru ? `Правило Профи для «${campaign.title || campaign.campaign_id}» создано (dry-run)` : "Pro rule created (dry-run)");
      }
    }

    if (!res.ok) setError(res.error);
    setSaving((s) => ({ ...s, [key]: false }));
  };

  const deleteRule = async (ruleId) => {
    if (!canMutate) return;
    const res = await safeCall(() =>
      request(`/api/v1/bidder/rules/${ruleId}`, {
        method: "DELETE",
        admin: true,
      }),
    );
    if (res.ok) {
      setRules((prev) => prev.filter((r) => r.rule_id !== ruleId));
      setError("");
    } else {
      setError(res.error);
    }
  };

  const resetAutoPause = async (rule) => {
    if (!canMutate || !rule) return;
    const key = `${rule.marketplace}:${rule.account_id}:${rule.campaign_id}`;
    setSaving((s) => ({ ...s, [key]: true }));
    setError("");
    const res = await safeCall(() =>
      request(`/api/v1/bidder/rules/${rule.rule_id}/reset-auto-pause`, {
        method: "POST",
        admin: true,
      }),
    );
    if (res.ok) {
      setRules((prev) => prev.map((r) => (r.rule_id === rule.rule_id ? res.data : r)));
      setNotice(ru ? "Авто-пауза сброшена" : "Auto-pause reset");
    } else {
      setError(res.error);
    }
    setSaving((s) => ({ ...s, [key]: false }));
  };

  const simulateRule = async (campaign, rule) => {
    if (!canSimulate || !rule) return;
    const key = campaignKey(campaign);
    setSimulating((s) => ({ ...s, [key]: true }));
    setError("");
    const res = await safeCall(() =>
      request(`/api/v1/bidder/rules/${rule.rule_id}/simulate`, {
        method: "POST",
      }),
    );
    if (res.ok) {
      setSimResults((prev) => ({ ...prev, [key]: res.data }));
    } else {
      setError(res.error);
    }
    setSimulating((s) => ({ ...s, [key]: false }));
  };

  const filtered = useMemo(() => {
    return accountFilter
      ? campaigns.filter((c) => c.account_id === accountFilter)
      : campaigns;
  }, [campaigns, accountFilter]);

  const accounts = useMemo(
    () => [...new Set(campaigns.map((c) => c.account_id))],
    [campaigns],
  );

  if (loading) return <Spinner />;

  const TABS = [
    { id: "rules", label: t("bidder.tabs.rules"), icon: Sliders },
    { id: "clusters", label: t("bidder.tabs.clusters"), icon: MagnifyingGlass },
    { id: "decisions", label: t("bidder.tabs.decisions"), icon: Brain },
  ];

  return (
    <div className="space-y-4">
      {/* Top Toolbar */}
      <section className="md3-card-elevated p-3.5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div data-tour="tabs" className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label={ru ? "Разделы биддера" : "Bidder sections"}>
            {TABS.map((tab) => {
              const Icon = tab.icon;
              const active = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => setActiveTab(tab.id)}
                  className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-semibold transition-colors active:scale-[0.96] ${
                    active
                      ? "bg-[var(--color-primary)] text-white"
                      : "border border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] hover:text-[var(--color-on-surface)]"
                  }`}
                >
                  <Icon size={15} aria-hidden="true" />
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </div>

          <div
            data-tour="mode"
            role="group"
            aria-label={ru ? "Режим интерфейса биддера" : "Bidder interface mode"}
            className="inline-flex rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-0.5"
          >
            <button
              type="button"
              aria-pressed={mode === "simple"}
              onClick={() => setMode("simple")}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-colors active:scale-[0.96] ${
                mode === "simple"
                  ? "bg-[var(--color-primary)] text-white"
                  : "text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
              }`}
            >
              {t("bidder.modes.simple")}
            </button>
            <button
              type="button"
              aria-pressed={mode === "pro"}
              onClick={() => setMode("pro")}
              className={`inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold transition-colors active:scale-[0.96] ${
                mode === "pro"
                  ? "bg-[var(--color-primary)] text-white"
                  : "text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
              }`}
            >
              <Sparkle size={13} aria-hidden="true" />
              <span>{t("bidder.modes.pro")}</span>
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--color-on-surface-variant)]">
          <Badge variant="default">
            {!marketplace ? (ru ? "Все площадки" : "All marketplaces") : marketplaceName(marketplace)}
            {accountId ? ` · ${accountId}` : ""}
          </Badge>
          {isViewer && (
            <Badge variant="warning">
              {ru ? `Режим чтения (${principal.role})` : `Read-only (${principal.role})`}
            </Badge>
          )}
          {!isViewer && principal && !canMutate && (
            <Badge variant="default">
              {ru ? `Симуляция и просмотр (${principal.role}; изменение правил — Admin)` : `Simulate & view (${principal.role})`}
            </Badge>
          )}
        </div>
      </section>

      {error && (
        <div role="alert" className="md3-card-elevated p-3 border-l-4 border-red-500 text-sm text-red-700">
          {error}
        </div>
      )}
      {notice && (
        <div className="md3-card-elevated p-3 border-l-4 border-[var(--color-primary)] text-sm text-[var(--color-on-surface)]">
          {notice}
        </div>
      )}

      {activeTab === "rules" && (
        <>
          {accounts.length > 1 && (
            <div data-tour="accounts" className="flex gap-2">
              <select
                aria-label={t("common.account")}
                value={accountFilter}
                onChange={(e) => setAccountFilter(e.target.value)}
                className="px-2.5 py-1.5 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] text-sm"
              >
                <option value="">{t("filters.all")}</option>
                {accounts.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
              </select>
            </div>
          )}

          {filtered.length === 0 && (
            <div className="text-center py-12 text-[var(--color-on-surface-variant)]">
              <Megaphone size={40} className="mx-auto mb-3 opacity-40" />
              <p className="font-semibold">{ru ? "Нет рекламных кампаний" : "No ad campaigns"}</p>
              <p className="text-sm mt-1">
                {ru ? "Кампании появятся после синхронизации с API маркетплейсов" : "Campaigns will appear after syncing with marketplace APIs"}
              </p>
            </div>
          )}

          <div className="grid gap-3">
            {filtered.map((campaign) => {
              const key = campaignKey(campaign);
              const rule = getRuleForCampaign(campaign);
              const isSaving = Boolean(saving[key]);
              const isSimulating = Boolean(simulating[key]);
              const sim = simResults[key];
              const isYm = campaign.marketplace === "ym";
              const isOzon = campaign.marketplace === "ozon";
              const draft = proDrafts[key] || buildProDraft(campaign, rule);
              const bidMode = rule?.bid_mode || draft.bid_mode;
              const bidUnitLabel = isYm ? "%" : bidMode === "cpc" ? "CPC ₽" : "CPM ₽";

              return (
                <motion.div
                  key={key}
                  layout
                  data-testid={`campaign-card-${campaign.campaign_id}`}
                  className="md3-card-elevated p-4 space-y-3"
                >
                  <div data-tour="campaign" className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="font-semibold text-sm text-[var(--color-on-surface)]">
                          {campaign.title || campaign.campaign_id}
                        </h3>
                        <Badge variant="default">{marketplaceName(campaign.marketplace)}</Badge>
                        {rule && (
                          <Badge variant="info">
                            {t(`bidder.strategies.${rule.strategy || "fixed_cpm"}`)}
                          </Badge>
                        )}
                        {isOzon && (
                          <Badge variant="default">
                            {bidMode === "cpc" ? "CPC" : "CPM"}
                          </Badge>
                        )}
                        {isYm && <Badge variant="default">{ru ? "Буст %" : "Boost %"}</Badge>}
                      </div>
                      <p className="text-xs text-[var(--color-on-surface-variant)] mt-0.5 font-mono">
                        {campaign.account_id} · {campaign.campaign_id}
                      </p>
                    </div>
                    <span
                      className={`px-2 py-0.5 rounded-full text-xs font-semibold ${
                        campaign.status === "active" || campaign.status === "running"
                          ? "bg-green-100 text-green-700"
                          : "bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)]"
                      }`}
                    >
                      {campaign.status || "—"}
                    </span>
                  </div>

                  {/* Auto-pause alert & reset button */}
                  {rule?.auto_paused && (
                    <div
                      data-testid={`auto-pause-banner-${rule.rule_id}`}
                      className="rounded-xl border border-[var(--color-error)]/40 bg-[var(--color-error-container)]/60 p-3 flex flex-wrap items-center justify-between gap-2 text-xs"
                    >
                      <div className="flex items-start gap-2 text-[var(--color-error)]">
                        <WarningCircle size={16} weight="fill" className="shrink-0 mt-0.5" aria-hidden="true" />
                        <div>
                          <span className="font-bold">{t("bidder.labels.autoPaused")}: </span>
                          <span>{rule.auto_pause_reason || (ru ? "Правило остановлено предохранителем" : "Rule paused by safety guard")}</span>
                        </div>
                      </div>
                      {canMutate && (
                        <button
                          type="button"
                          disabled={isSaving}
                          onClick={() => resetAutoPause(rule)}
                          className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--color-surface)] border border-[var(--color-error)]/40 px-3 py-1.5 font-semibold text-[var(--color-error)] hover:bg-[var(--color-surface-container-low)] active:scale-[0.96] transition-transform disabled:opacity-50"
                        >
                          <ArrowCounterClockwise size={13} aria-hidden="true" />
                          <span>{t("bidder.labels.resetAutoPause")}</span>
                        </button>
                      )}
                    </div>
                  )}

                  {/* A/B Hold Badge */}
                  <AbHoldBadge
                    rule={rule}
                    activeNotes={activeNotes}
                    canEdit={canMutate}
                    proMode={mode === "pro"}
                    onChangeNoteId={(noteId) => {
                      const nextDraft = { ...draft, ab_hold_note_id: noteId };
                      setProDrafts((p) => ({ ...p, [key]: nextDraft }));
                      if (rule) upsertRule(campaign, "ab_hold_note_id", noteId);
                    }}
                  />

                  {/* Quick sliders & Simple controls (always present for data-tour anchors) */}
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div data-tour="bid">
                      <label className="flex items-center justify-between text-xs font-semibold text-[var(--color-on-surface-variant)] mb-1">
                        <span>
                          {isYm
                            ? (ru ? "Ставка буста, %" : "Boost bid, %")
                            : isOzon && bidMode === "cpc"
                              ? (ru ? "Целевой CPC, ₽" : "Target CPC, ₽")
                              : (ru ? "Целевой CPM, ₽" : "Target CPM, ₽")}
                        </span>
                        <span className="font-mono tabular-nums">
                          {isYm ? `${Number(rule?.target_cpm ?? 0).toFixed(2)} %` : moneyFmt(rule?.target_cpm ?? 0)}
                        </span>
                      </label>
                      <CommitRange
                        min={isYm ? 0.5 : 0}
                        max={isYm ? 99.99 : isOzon && bidMode === "cpc" ? 200 : 1000}
                        step={isYm ? 0.01 : isOzon && bidMode === "cpc" ? 1 : 5}
                        disabled={!canMutate || isSaving}
                        value={rule?.target_cpm ?? (isYm ? 0.5 : 0)}
                        onCommit={(v) => upsertRule(campaign, "target_cpm", v)}
                        className="w-full accent-[var(--color-primary)]"
                      />
                      <div className="flex justify-between text-xs text-[var(--color-on-surface-variant)] mt-0.5 tabular-nums">
                        <span>{isYm ? "0,5 %" : "0"}</span>
                        <span>{isYm ? "99,99 %" : isOzon && bidMode === "cpc" ? "200 ₽" : "1 000 ₽"}</span>
                      </div>
                    </div>

                    <div data-tour="max">
                      <label className="flex items-center justify-between text-xs font-semibold text-[var(--color-on-surface-variant)] mb-1">
                        <span>
                          {isYm
                            ? (ru ? "Максимальная ставка, %" : "Max boost, %")
                            : (ru ? `Максимальная ставка (${bidUnitLabel})` : `Max Bid (${bidUnitLabel})`)}
                        </span>
                        <span className="font-mono tabular-nums">
                          {isYm ? `${Number(rule?.max_cpm ?? 0).toFixed(2)} %` : moneyFmt(rule?.max_cpm ?? 0)}
                        </span>
                      </label>
                      <CommitRange
                        min={0}
                        max={isYm ? 99.99 : isOzon && bidMode === "cpc" ? 500 : 2000}
                        step={isYm ? 0.01 : isOzon && bidMode === "cpc" ? 1 : 10}
                        disabled={!canMutate || isSaving}
                        value={rule?.max_cpm ?? 0}
                        onCommit={(v) => upsertRule(campaign, "max_cpm", v)}
                        className="w-full accent-[var(--color-warning)]"
                      />
                      <div className="flex justify-between text-xs text-[var(--color-on-surface-variant)] mt-0.5 tabular-nums">
                        <span>0</span>
                        <span>{isYm ? "99,99 %" : isOzon && bidMode === "cpc" ? "500 ₽" : "2 000 ₽"}</span>
                      </div>
                    </div>

                    {!isYm && (
                      <div data-tour="position">
                        <label className="flex items-center justify-between text-xs font-semibold text-[var(--color-on-surface-variant)] mb-1">
                          <span>{ru ? "Целевая позиция" : "Target Position"}</span>
                          <span className="font-mono tabular-nums">{rule?.target_position ?? 0}</span>
                        </label>
                        <CommitRange
                          min={0}
                          max={100}
                          step={1}
                          disabled={!canMutate || isSaving}
                          value={rule?.target_position ?? 0}
                          onCommit={(v) => upsertRule(campaign, "target_position", v)}
                          className="w-full accent-[var(--color-primary)]"
                        />
                        <div className="flex justify-between text-xs text-[var(--color-on-surface-variant)] mt-0.5 tabular-nums">
                          <span>0</span>
                          <span>100</span>
                        </div>
                      </div>
                    )}

                    {/* Product ID / Seller SKU input */}
                    <div className="flex flex-col gap-2">
                      {isYm ? (
                        <label className="flex flex-col gap-1 text-xs font-semibold text-[var(--color-on-surface-variant)]">
                          <span>{ru ? "SKU продавца (offer_id)" : "Seller SKU (offer_id)"}</span>
                          <input
                            data-tour="article"
                            type="text"
                            maxLength={128}
                            disabled={!!rule || !canMutate}
                            value={rule ? (rule.product_id || "") : (bodySku[key] ?? "")}
                            onChange={(e) => setBodySku((s) => ({ ...s, [key]: e.target.value }))}
                            className="px-2 py-1 rounded border border-[var(--color-outline)] bg-[var(--color-surface)] font-mono text-sm"
                          />
                        </label>
                      ) : (
                        <label data-tour="article" className="text-xs font-semibold text-[var(--color-on-surface-variant)]">
                          <span>{ru ? "Артикул площадки (ID товара)" : "Marketplace Product ID"}</span>
                          <input
                            type="text"
                            inputMode="numeric"
                            value={rule ? (rule.product_id ?? "") : (bodySku[key] ?? "")}
                            onChange={(e) => setBodySku((s) => ({ ...s, [key]: e.target.value }))}
                            onBlur={(e) => {
                              if (!rule && canMutate && e.target.value.trim()) {
                                upsertRule(campaign, "product_id", e.target.value.trim());
                              }
                            }}
                            disabled={!!rule || !canMutate}
                            className="mt-1 w-full px-2 py-1 rounded border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm font-mono"
                          />
                        </label>
                      )}

                      <DryRunToggle
                        rule={rule}
                        disabled={isSaving || !canMutate}
                        onChange={(v) => upsertRule(campaign, "dry_run", v)}
                      />
                    </div>
                  </div>

                  {/* Card footer actions: Simulate, Save indicator, Delete */}
                  <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-[var(--color-outline-variant)]">
                    <div className="text-xs text-[var(--color-on-surface-variant)] tabular-nums flex flex-wrap gap-3">
                      {campaign.current_cpm !== null && campaign.current_cpm !== undefined && (
                        <span>
                          {isYm ? (ru ? "Текущая ставка" : "Current boost") : (ru ? "Текущий CPM" : "Current CPM")}:{" "}
                          <strong className="font-mono text-[var(--color-on-surface)]">
                            {isYm ? `${Number(campaign.current_cpm).toFixed(2)} %` : moneyFmt(campaign.current_cpm)}
                          </strong>
                        </span>
                      )}
                      {campaign.current_cpc !== null && campaign.current_cpc !== undefined && (
                        <span>
                          {ru ? "Текущий CPC" : "Current CPC"}:{" "}
                          <strong className="font-mono text-[var(--color-on-surface)]">
                            {moneyFmt(campaign.current_cpc)}
                          </strong>
                        </span>
                      )}
                      {campaign.daily_budget !== null && campaign.daily_budget !== undefined && (
                        <span>
                          {ru ? "Бюджет/день" : "Daily budget"}:{" "}
                          <strong className="font-mono text-[var(--color-on-surface)]">
                            {moneyFmt(campaign.daily_budget)}
                          </strong>
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-2">
                      {isSaving && <FloppyDisk size={16} className="animate-spin text-[var(--color-primary)]" />}
                      {rule && canSimulate && (
                        <button
                          type="button"
                          data-tour="simulate"
                          disabled={isSimulating}
                          onClick={() => simulateRule(campaign, rule)}
                          className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-1.5 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform disabled:opacity-50"
                        >
                          <Play size={13} weight="fill" aria-hidden="true" />
                          <span>{isSimulating ? (ru ? "Расчёт…" : "Simulating…") : t("bidder.labels.simulate")}</span>
                        </button>
                      )}
                      {rule && canMutate && (
                        <button
                          type="button"
                          data-tour="delete"
                          onClick={() => deleteRule(rule.rule_id)}
                          className="p-2 rounded-lg hover:bg-red-50 text-red-500 transition-colors active:scale-[0.96]"
                          title={ru ? "Удалить правило" : "Delete rule"}
                          aria-label={ru ? `Удалить правило ${campaign.title || campaign.campaign_id}` : `Delete rule ${campaign.title || campaign.campaign_id}`}
                        >
                          <Trash size={16} />
                        </button>
                      )}
                    </div>
                  </div>

                  {/* Simulation Preview */}
                  {sim && (
                    <div
                      data-testid={`sim-result-${rule?.rule_id || campaign.campaign_id}`}
                      className="rounded-xl border border-[var(--color-primary)]/35 bg-[var(--color-primary-container)]/35 p-3 text-xs space-y-1.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge variant="info">{ru ? "Симуляция" : "Simulation"}</Badge>
                          <Badge variant="default">{sim.action_type}</Badge>
                          {sim.maturity_tier && <Badge variant="default">{sim.maturity_tier}</Badge>}
                          {sim.ab_hold_applied && <Badge variant="warning">A/B Hold</Badge>}
                        </div>
                        <span className="font-mono text-[11px] text-[var(--color-on-surface-variant)]">
                          {sim.reason_code}
                        </span>
                      </div>
                      <p className="font-medium text-[var(--color-on-surface)]">{sim.reason_human}</p>
                      <div className="flex flex-wrap gap-3 text-[11px] text-[var(--color-on-surface-variant)] tabular-nums">
                        <span>
                          {ru ? "Ставка:" : "Bid:"}{" "}
                          <strong className="font-mono text-[var(--color-on-surface)]">
                            {isYm
                              ? `${nullableNumberFmt(sim.before_bid, 2)}% → ${nullableNumberFmt(sim.after_bid, 2)}%`
                              : `${nullableMoneyFmt(sim.before_bid)} → ${nullableMoneyFmt(sim.after_bid)}`}
                          </strong>
                        </span>
                        {sim.resolve_cpo_rub !== null && sim.resolve_cpo_rub !== undefined && (
                          <span>Resolve CPO: <strong className="font-mono">{nullableMoneyFmt(sim.resolve_cpo_rub)}</strong></span>
                        )}
                        {sim.estimated_ctr !== null && sim.estimated_ctr !== undefined && (
                          <span>CTR: <strong className="font-mono">{nullableNumberFmt(sim.estimated_ctr * 100, 2)}%</strong></span>
                        )}
                        {sim.estimated_cr !== null && sim.estimated_cr !== undefined && (
                          <span>CR: <strong className="font-mono">{nullableNumberFmt(sim.estimated_cr * 100, 2)}%</strong></span>
                        )}
                      </div>
                    </div>
                  )}

                  {/* Pro mode panels */}
                  {mode === "pro" && (
                    <div className="space-y-3 pt-1">
                      <StrategySelector
                        marketplace={campaign.marketplace}
                        draft={draft}
                        onChange={(nextDraft) => setProDrafts((p) => ({ ...p, [key]: nextDraft }))}
                        onSave={(nextDraft) => saveProDraft(campaign, nextDraft)}
                        saving={isSaving}
                        disabled={!canMutate}
                        hasRule={Boolean(rule)}
                      />

                      <ScheduleGrid7x24
                        schedule={draft.schedule}
                        disabled={!canMutate || isSaving}
                        onChange={(nextSchedule) =>
                          setProDrafts((p) => ({
                            ...p,
                            [key]: { ...draft, schedule: nextSchedule },
                          }))
                        }
                      />
                    </div>
                  )}
                </motion.div>
              );
            })}
          </div>

          <ActionLog source="bidder" />
        </>
      )}

      {activeTab === "clusters" && (
        <ClusterTable
          marketplace={marketplace}
          accountId={accountId}
          rules={rules}
          campaigns={campaigns}
          canEdit={canMutate}
        />
      )}

      {activeTab === "decisions" && (
        <DecisionTimeline
          marketplace={marketplace}
          accountId={accountId}
        />
      )}
    </div>
  );
}
