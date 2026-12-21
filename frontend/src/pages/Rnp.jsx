import { useCallback, useEffect, useMemo, useState } from "react";
import { FileXls, NotePencil, Table, Target, ChartLineUp, Megaphone } from "@phosphor-icons/react";
import { downloadFile, getCurrentPrincipal, request, safeCall } from "../utils/api.js";
import { usePageFilters } from "../utils/usePageFilters.js";
import { marketplaceName } from "../utils/formats.js";
import { Badge } from "../components/StatusChip.jsx";
import PacingBanner from "../components/rnp/PacingBanner.jsx";
import PlanEditor from "../components/rnp/PlanEditor.jsx";
import RnpMatrix from "../components/rnp/RnpMatrix.jsx";
import SkuAdjustmentsTab from "../components/rnp/SkuAdjustmentsTab.jsx";
import NotesDrawer from "../components/rnp/NotesDrawer.jsx";

const TABS = [
  { id: "monitoring", label: "Мониторинг", icon: ChartLineUp },
  { id: "plan", label: "План", icon: Target },
  { id: "matrix", label: "РНП по дням", icon: Table },
  { id: "adjustments", label: "Внеш. реклама и самовыкупы", icon: Megaphone },
];

const FINANCE_STATUS_META = {
  complete: { label: "Финансы полные", variant: "success" },
  partial: { label: "Финансы частичные", variant: "warning" },
  missing: { label: "Нет фин. отчётов", variant: "error" },
  rate_limited: { label: "Лимит API площадки", variant: "warning" },
};

export default function Rnp() {
  const { dateFrom, dateTo, marketplace, accountId } = usePageFilters();
  const [activeTab, setActiveTab] = useState("monitoring");
  const [groupBy, setGroupBy] = useState("sku");
  const [principal, setPrincipal] = useState(null);
  const [accounts, setAccounts] = useState([]);

  const [monitoring, setMonitoring] = useState(null);
  const [monLoading, setMonLoading] = useState(true);
  const [monError, setMonError] = useState("");

  const [pulse, setPulse] = useState(null);
  const [pulseLoading, setPulseLoading] = useState(false);
  const [pulseError, setPulseError] = useState("");

  const [notesCount, setNotesCount] = useState(0);
  const [notesOpen, setNotesOpen] = useState(false);
  const [noteInitialDate, setNoteInitialDate] = useState("");
  const [noteInitialProductId, setNoteInitialProductId] = useState("");

  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const [revision, setRevision] = useState(0);

  const mpParam = marketplace || "all";

  useEffect(() => {
    safeCall(() => getCurrentPrincipal()).then((res) => {
      if (res.ok) setPrincipal(res.data);
    });
    safeCall(() => request("/api/v1/accounts", { admin: true })).then((res) => {
      if (res.ok && Array.isArray(res.data)) setAccounts(res.data);
    });
  }, []);

  const canEdit = useMemo(() => {
    if (!principal) return false;
    if (principal.auth_method === "admin_key") return true;
    return ["manager", "admin", "owner"].includes(String(principal.role || "").toLowerCase());
  }, [principal]);

  const loadMonitoring = useCallback(async () => {
    setMonLoading(true);
    setMonError("");
    try {
      const data = await request("/api/v1/rnp/monitoring", {
        query: {
          as_of_date: dateTo,
          marketplace: mpParam,
          account_id: accountId || undefined,
        },
      });
      setMonitoring(data);
    } catch (err) {
      setMonError(err.message || "Не удалось загрузить мониторинг РНП");
    } finally {
      setMonLoading(false);
    }
  }, [dateTo, mpParam, accountId]);

  const loadPulse = useCallback(async () => {
    setPulseLoading(true);
    setPulseError("");
    try {
      const data = await request("/api/v1/rnp/pulse", {
        query: {
          date_from: dateFrom,
          date_to: dateTo,
          marketplace: mpParam,
          account_id: accountId || undefined,
          group_by: groupBy,
        },
      });
      setPulse(data);
    } catch (err) {
      setPulseError(err.message || "Не удалось загрузить матрицу РНП");
    } finally {
      setPulseLoading(false);
    }
  }, [dateFrom, dateTo, mpParam, accountId, groupBy]);

  const loadNotesCount = useCallback(async () => {
    const res = await safeCall(() =>
      request("/api/v1/notes/timeline", {
        query: {
          date_from: dateFrom,
          date_to: dateTo,
          marketplace: mpParam,
          account_id: accountId || undefined,
        },
      }),
    );
    if (res.ok && Array.isArray(res.data)) {
      setNotesCount(res.data.length);
    }
  }, [dateFrom, dateTo, mpParam, accountId]);

  useEffect(() => {
    loadMonitoring();
    loadNotesCount();
  }, [loadMonitoring, loadNotesCount, revision]);

  useEffect(() => {
    if (activeTab === "matrix") {
      loadPulse();
    }
  }, [activeTab, loadPulse, revision]);

  const handleExportXlsx = async () => {
    setExporting(true);
    setExportError("");
    try {
      const qs = new URLSearchParams({
        date_from: dateFrom,
        date_to: dateTo,
        marketplace: mpParam,
      });
      if (accountId) qs.set("account_id", accountId);
      await downloadFile(
        `/api/v1/rnp/export.xlsx?${qs.toString()}`,
        `rnp_${dateFrom}_${dateTo}.xlsx`,
      );
    } catch (err) {
      setExportError(err.message || "Не удалось выгрузить Excel");
    } finally {
      setExporting(false);
    }
  };

  const openNotesForDay = (dayIso, prodId = "") => {
    setNoteInitialDate(dayIso || "");
    setNoteInitialProductId(prodId || "");
    setNotesOpen(true);
  };

  const activeCoverage = activeTab === "matrix" && pulse ? pulse : monitoring;
  const finMeta = FINANCE_STATUS_META[activeCoverage?.finance_status] || null;
  const triggerRefresh = () => setRevision((v) => v + 1);

  return (
    <div className="space-y-4">
      {/* Top toolbar */}
      <section className="md3-card-elevated p-3.5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div data-tour="tabs" className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="Разделы РНП">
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

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-tour="notes"
              onClick={() => openNotesForDay("", "")}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform"
            >
              <NotePencil size={15} aria-hidden="true" />
              <span>Гипотезы и заметки</span>
              {notesCount > 0 && <Badge variant="info">{notesCount}</Badge>}
            </button>

            <button
              type="button"
              data-tour="excel"
              disabled={exporting}
              onClick={handleExportXlsx}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 active:scale-[0.96] transition-transform"
            >
              <FileXls size={15} aria-hidden="true" />
              <span>{exporting ? "Формирование…" : "Экспорт XLSX"}</span>
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--color-on-surface-variant)]">
          <Badge variant="default">
            {mpParam === "all" ? "Все площадки" : marketplaceName(mpParam)}
            {accountId ? ` · ${accountId}` : ""}
          </Badge>
          {finMeta && <Badge variant={finMeta.variant}>{finMeta.label}</Badge>}
          {activeCoverage?.is_estimated && (
            <Badge variant="warning" >
              Оценка: {activeCoverage.data_status_reason || "неполное покрытие данных"}
            </Badge>
          )}
          {!canEdit && principal && (
            <Badge variant="default">Режим чтения ({principal.role})</Badge>
          )}
        </div>

        {exportError && (
          <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {exportError}
          </div>
        )}
      </section>

      {activeTab === "monitoring" && (
        <PacingBanner
          monitoring={monitoring}
          loading={monLoading}
          error={monError}
          onGoToPlan={() => setActiveTab("plan")}
        />
      )}

      {activeTab === "plan" && (
        <PlanEditor
          canEdit={canEdit}
          marketplace={marketplace}
          accountId={accountId}
          accounts={accounts}
          onSaved={triggerRefresh}
        />
      )}

      {activeTab === "matrix" && (
        <RnpMatrix
          pulse={pulse}
          loading={pulseLoading}
          error={pulseError}
          groupBy={groupBy}
          onGroupByChange={setGroupBy}
          onOpenNotesForDay={openNotesForDay}
        />
      )}

      {activeTab === "adjustments" && (
        <SkuAdjustmentsTab
          canEdit={canEdit}
          marketplace={marketplace}
          accountId={accountId}
          dateFrom={dateFrom}
          dateTo={dateTo}
          accounts={accounts}
          onChanged={triggerRefresh}
        />
      )}

      <NotesDrawer
        open={notesOpen}
        onClose={() => setNotesOpen(false)}
        canEdit={canEdit}
        marketplace={marketplace}
        accountId={accountId}
        dateFrom={dateFrom}
        dateTo={dateTo}
        initialDate={noteInitialDate}
        initialProductId={noteInitialProductId}
        accounts={accounts}
        onChanged={triggerRefresh}
      />
    </div>
  );
}
