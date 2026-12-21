import { useEffect, useMemo, useState } from "react";
import { X, Plus, PencilSimple, Trash, NotePencil, ShieldCheck } from "@phosphor-icons/react";
import { request } from "../../utils/api.js";
import { isoDay, marketplaceName, ruDate } from "../../utils/formats.js";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";

const NOTE_TYPES = [
  { id: "hypothesis", label: "Гипотеза" },
  { id: "price_change", label: "Изменение цены" },
  { id: "content_change", label: "Контент / карточка" },
  { id: "promo", label: "Акция / промо" },
  { id: "ad_change", label: "Реклама / ставки" },
  { id: "other", label: "Другое" },
];

const NOTE_STATUSES = [
  { id: "active", label: "Активна", variant: "info" },
  { id: "confirmed", label: "Подтверждена", variant: "success" },
  { id: "rejected", label: "Отклонена", variant: "error" },
  { id: "archived", label: "Архив", variant: "default" },
];

const TYPE_LABEL = Object.fromEntries(NOTE_TYPES.map((t) => [t.id, t.label]));
const STATUS_META = Object.fromEntries(NOTE_STATUSES.map((s) => [s.id, s]));

const inputCls =
  "w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-sm text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)]";

export default function NotesDrawer({
  open,
  onClose,
  canEdit,
  marketplace,
  accountId,
  dateFrom,
  dateTo,
  initialDate = "",
  initialProductId = "",
  accounts = [],
  onChanged,
}) {
  const [notes, setNotes] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [filterType, setFilterType] = useState("");
  const [filterStatus, setFilterStatus] = useState("");
  const [search, setSearch] = useState("");
  const [editingId, setEditingId] = useState(null);

  const blankForm = () => ({
    note_date: initialDate || dateTo || isoDay(0),
    marketplace: marketplace || "all",
    account_id: marketplace && accountId ? accountId : "",
    product_id: initialProductId || "",
    offer_id: "",
    note_type: "hypothesis",
    title: "",
    hypothesis_text: "",
    result_text: "",
    status: "active",
    ab_hold_enabled: false,
    ab_start_date: "",
    ab_end_date: "",
  });

  const [form, setForm] = useState(blankForm);

  useEffect(() => {
    if (!open) return;
    setForm((prev) => ({
      ...prev,
      note_date: initialDate || prev.note_date || dateTo || isoDay(0),
      product_id: initialProductId || prev.product_id,
      marketplace: marketplace || prev.marketplace || "all",
      account_id: marketplace && accountId ? accountId : prev.account_id,
    }));
  }, [open, initialDate, initialProductId, marketplace, accountId, dateTo]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const loadNotes = async () => {
    setLoading(true);
    setError("");
    try {
      const data = await request("/api/v1/notes", {
        query: {
          date_from: dateFrom,
          date_to: dateTo,
          marketplace: marketplace || "all",
          account_id: accountId || undefined,
          note_type: filterType || undefined,
          status: filterStatus || undefined,
        },
      });
      setNotes(Array.isArray(data) ? data : []);
    } catch (err) {
      setError(err.message || "Не удалось загрузить журнал заметок");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) loadNotes();
  }, [open, dateFrom, dateTo, marketplace, accountId, filterType, filterStatus]);

  const filteredNotes = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return notes;
    return notes.filter((n) =>
      [n.title, n.hypothesis_text, n.result_text, n.product_id, n.offer_id].some((v) =>
        String(v || "").toLowerCase().includes(q),
      ),
    );
  }, [notes, search]);

  const availableAccounts = useMemo(() => {
    if (!form.marketplace || form.marketplace === "all") return [];
    return accounts.filter((a) => a.marketplace === form.marketplace);
  }, [accounts, form.marketplace]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!canEdit) return;
    setSaving(true);
    setError("");
    try {
      const payload = {
        marketplace: form.marketplace || "all",
        account_id: form.marketplace === "all" ? "" : (form.account_id || "").trim(),
        product_id: (form.product_id || "").trim(),
        offer_id: (form.offer_id || "").trim(),
        note_date: form.note_date,
        note_type: form.note_type,
        title: form.title.trim(),
        hypothesis_text: form.hypothesis_text.trim(),
        result_text: form.result_text.trim(),
        status: form.status,
        ab_hold_enabled: Boolean(form.ab_hold_enabled),
        ab_start_date: form.ab_hold_enabled && form.ab_start_date ? form.ab_start_date : null,
        ab_end_date: form.ab_hold_enabled && form.ab_end_date ? form.ab_end_date : null,
      };
      if (editingId) {
        await request(`/api/v1/notes/${editingId}`, { method: "PATCH", body: payload });
      } else {
        await request("/api/v1/notes", { method: "POST", body: payload });
      }
      setEditingId(null);
      setForm(blankForm());
      await loadNotes();
      onChanged?.();
    } catch (err) {
      setError(err.message || "Не удалось сохранить заметку");
    } finally {
      setSaving(false);
    }
  };

  const startEdit = (n) => {
    setEditingId(n.note_id);
    setForm({
      note_date: n.note_date,
      marketplace: n.marketplace || "all",
      account_id: n.account_id || "",
      product_id: n.product_id || "",
      offer_id: n.offer_id || "",
      note_type: n.note_type || "hypothesis",
      title: n.title || "",
      hypothesis_text: n.hypothesis_text || "",
      result_text: n.result_text || "",
      status: n.status || "active",
      ab_hold_enabled: Boolean(n.ab_hold_enabled),
      ab_start_date: n.ab_start_date || "",
      ab_end_date: n.ab_end_date || "",
    });
  };

  const handleDelete = async (noteId) => {
    if (!canEdit) return;
    setSaving(true);
    setError("");
    try {
      await request(`/api/v1/notes/${noteId}`, { method: "DELETE" });
      await loadNotes();
      onChanged?.();
    } catch (err) {
      setError(err.message || "Не удалось удалить заметку");
    } finally {
      setSaving(false);
    }
  };

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/40"
      role="dialog"
      aria-modal="true"
      aria-label="Журнал гипотез и заметок"
      onClick={onClose}
    >
      <div
        className="w-full max-w-xl h-full flex flex-col bg-[var(--color-surface)] border-l border-[var(--color-outline-variant)] shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-3 px-5 py-4 border-b border-[var(--color-outline-variant)]">
          <div className="flex items-center gap-2 min-w-0">
            <NotePencil size={20} className="text-[var(--color-primary)] shrink-0" aria-hidden="true" />
            <div className="min-w-0">
              <h2 className="text-base font-bold text-[var(--color-on-surface)] truncate">
                Журнал гипотез и заметок
              </h2>
              <p className="text-xs text-[var(--color-on-surface-variant)]">
                Привязка событий к матрице РНП, воронке «До / После» и рекламным графикам
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть журнал"
            className="min-w-10 min-h-10 flex items-center justify-center rounded-xl text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform"
          >
            <X size={18} />
          </button>
        </div>

        <div className="flex-1 overflow-auto p-5 space-y-5">
          {error && (
            <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-3 text-xs text-[var(--color-error)]">
              {error}
            </div>
          )}

          {!canEdit && (
            <div className="flex items-center gap-2 rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] px-3 py-2 text-xs text-[var(--color-on-surface-variant)]">
              <ShieldCheck size={16} aria-hidden="true" />
              <span>Только просмотр: добавление и изменение заметок доступно ролям Менеджер / Админ / Владелец.</span>
            </div>
          )}

          {canEdit && (
            <form onSubmit={handleSubmit} className="md3-card p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-bold text-[var(--color-on-surface)]">
                  {editingId ? "Редактировать заметку" : "Новая гипотеза / заметка"}
                </h3>
                {editingId && (
                  <button
                    type="button"
                    onClick={() => {
                      setEditingId(null);
                      setForm(blankForm());
                    }}
                    className="text-xs text-[var(--color-primary)] hover:underline"
                  >
                    Отмена редактирования
                  </button>
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <label className="space-y-1 text-xs">
                  <span className="font-semibold text-[var(--color-on-surface-variant)]">Дата события</span>
                  <input
                    type="date"
                    required
                    value={form.note_date}
                    onChange={(e) => setForm((f) => ({ ...f, note_date: e.target.value }))}
                    className={inputCls}
                  />
                </label>

                <label className="space-y-1 text-xs">
                  <span className="font-semibold text-[var(--color-on-surface-variant)]">Тип</span>
                  <select
                    value={form.note_type}
                    onChange={(e) => setForm((f) => ({ ...f, note_type: e.target.value }))}
                    className={inputCls}
                  >
                    {NOTE_TYPES.map((nt) => (
                      <option key={nt.id} value={nt.id}>{nt.label}</option>
                    ))}
                  </select>
                </label>

                <label className="space-y-1 text-xs">
                  <span className="font-semibold text-[var(--color-on-surface-variant)]">Площадка</span>
                  <select
                    value={form.marketplace}
                    onChange={(e) => {
                      const nextMp = e.target.value;
                      const matchingAccounts =
                        nextMp === "all" ? [] : accounts.filter((a) => a.marketplace === nextMp);
                      setForm((f) => {
                        const stillValid =
                          nextMp !== "all" && matchingAccounts.some((a) => a.account_id === f.account_id);
                        return {
                          ...f,
                          marketplace: nextMp,
                          account_id:
                            nextMp === "all"
                              ? ""
                              : stillValid
                                ? f.account_id
                                : matchingAccounts[0]?.account_id || "",
                        };
                      });
                    }}
                    className={inputCls}
                  >
                    <option value="all">Все площадки</option>
                    <option value="wb">Wildberries</option>
                    <option value="ozon">Ozon</option>
                    <option value="ym">Яндекс Маркет</option>
                  </select>
                </label>

                <label className="space-y-1 text-xs">
                  <span className="font-semibold text-[var(--color-on-surface-variant)]">Кабинет (опц.)</span>
                  {availableAccounts.length > 0 ? (
                    <select
                      value={form.account_id}
                      onChange={(e) => setForm((f) => ({ ...f, account_id: e.target.value }))}
                      className={inputCls}
                    >
                      <option value="">Все кабинеты</option>
                      {availableAccounts.map((a) => (
                        <option key={a.account_id} value={a.account_id}>
                          {a.title || a.account_id}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      type="text"
                      placeholder={form.marketplace === "all" ? "Не требуется" : "ID кабинета"}
                      disabled={form.marketplace === "all"}
                      value={form.account_id}
                      onChange={(e) => setForm((f) => ({ ...f, account_id: e.target.value }))}
                      className={inputCls}
                    />
                  )}
                </label>

                <label className="space-y-1 text-xs">
                  <span className="font-semibold text-[var(--color-on-surface-variant)]">Артикул площадки (опц.)</span>
                  <input
                    type="text"
                    placeholder="Пусто = на весь кабинет"
                    value={form.product_id}
                    onChange={(e) => setForm((f) => ({ ...f, product_id: e.target.value }))}
                    className={inputCls}
                  />
                </label>

                <label className="space-y-1 text-xs">
                  <span className="font-semibold text-[var(--color-on-surface-variant)]">Статус</span>
                  <select
                    value={form.status}
                    onChange={(e) => setForm((f) => ({ ...f, status: e.target.value }))}
                    className={inputCls}
                  >
                    {NOTE_STATUSES.map((st) => (
                      <option key={st.id} value={st.id}>{st.label}</option>
                    ))}
                  </select>
                </label>
              </div>

              <label className="block space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">Заголовок</span>
                <input
                  type="text"
                  required
                  maxLength={200}
                  placeholder="Например: Снизили цену на 5% и обновили главное фото"
                  value={form.title}
                  onChange={(e) => setForm((f) => ({ ...f, title: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="block space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">Гипотеза / описание</span>
                <textarea
                  rows={2}
                  placeholder="Ожидаемый эффект по конверсии, ДРР или марже"
                  value={form.hypothesis_text}
                  onChange={(e) => setForm((f) => ({ ...f, hypothesis_text: e.target.value }))}
                  className={inputCls}
                />
              </label>

              {editingId && (
                <label className="block space-y-1 text-xs">
                  <span className="font-semibold text-[var(--color-on-surface-variant)]">Фактический результат</span>
                  <textarea
                    rows={2}
                    placeholder="Что изменилось по факту"
                    value={form.result_text}
                    onChange={(e) => setForm((f) => ({ ...f, result_text: e.target.value }))}
                    className={inputCls}
                  />
                </label>
              )}

              <div className="space-y-2 pt-1">
                <label className="inline-flex items-center gap-2 text-xs font-medium text-[var(--color-on-surface)] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={form.ab_hold_enabled}
                    onChange={(e) => setForm((f) => ({ ...f, ab_hold_enabled: e.target.checked }))}
                  />
                  <span>Зафиксировать A/B-удержание цены (задел Волны 2)</span>
                </label>
                {form.ab_hold_enabled && (
                  <div className="grid grid-cols-2 gap-2">
                    <label className="space-y-1 text-xs">
                      <span className="text-[var(--color-on-surface-variant)]">Начало A/B</span>
                      <input
                        type="date"
                        value={form.ab_start_date}
                        onChange={(e) => setForm((f) => ({ ...f, ab_start_date: e.target.value }))}
                        className={inputCls}
                      />
                    </label>
                    <label className="space-y-1 text-xs">
                      <span className="text-[var(--color-on-surface-variant)]">Конец A/B</span>
                      <input
                        type="date"
                        value={form.ab_end_date}
                        onChange={(e) => setForm((f) => ({ ...f, ab_end_date: e.target.value }))}
                        className={inputCls}
                      />
                    </label>
                  </div>
                )}
              </div>

              <div className="flex justify-end">
                <button
                  type="submit"
                  disabled={saving}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--color-primary)] px-4 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform"
                >
                  <Plus size={14} aria-hidden="true" />
                  {saving ? "Сохранение…" : editingId ? "Сохранить изменения" : "Добавить заметку"}
                </button>
              </div>
            </form>
          )}

          {/* Filters */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
            <input
              type="text"
              placeholder="Поиск по тексту или SKU"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className={inputCls}
            />
            <select value={filterType} onChange={(e) => setFilterType(e.target.value)} className={inputCls}>
              <option value="">Все типы</option>
              {NOTE_TYPES.map((nt) => (
                <option key={nt.id} value={nt.id}>{nt.label}</option>
              ))}
            </select>
            <select value={filterStatus} onChange={(e) => setFilterStatus(e.target.value)} className={inputCls}>
              <option value="">Все статусы</option>
              {NOTE_STATUSES.map((st) => (
                <option key={st.id} value={st.id}>{st.label}</option>
              ))}
            </select>
          </div>

          {loading ? (
            <Spinner />
          ) : !filteredNotes.length ? (
            <EmptyState message="Заметки и гипотезы за выбранный период не найдены" />
          ) : (
            <div className="space-y-3">
              {filteredNotes.map((n) => {
                const stMeta = STATUS_META[n.status] || STATUS_META.active;
                return (
                  <article key={n.note_id} className="md3-card-elevated p-3.5 space-y-2">
                    <div className="flex items-start justify-between gap-2">
                      <div className="space-y-1 min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-xs font-semibold text-[var(--color-primary)]">
                            {ruDate(n.note_date)}
                          </span>
                          <Badge variant="default">{TYPE_LABEL[n.note_type] || n.note_type}</Badge>
                          <Badge variant={stMeta.variant}>{stMeta.label}</Badge>
                          {n.ab_hold_enabled && <Badge variant="warning">A/B удержание</Badge>}
                        </div>
                        <h4 className="text-sm font-bold text-[var(--color-on-surface)]">{n.title}</h4>
                      </div>

                      {canEdit && (
                        <div className="flex items-center gap-1 shrink-0">
                          <button
                            type="button"
                            onClick={() => startEdit(n)}
                            aria-label={`Редактировать ${n.title}`}
                            className="p-1.5 rounded-lg text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform"
                          >
                            <PencilSimple size={15} />
                          </button>
                          <button
                            type="button"
                            onClick={() => handleDelete(n.note_id)}
                            aria-label={`Удалить ${n.title}`}
                            className="p-1.5 rounded-lg text-[var(--color-error)] hover:bg-[var(--color-error-container)]/50 active:scale-[0.96] transition-transform"
                          >
                            <Trash size={15} />
                          </button>
                        </div>
                      )}
                    </div>

                    <div className="text-[11px] text-[var(--color-on-surface-variant)] flex flex-wrap gap-2">
                      <span>{n.marketplace === "all" ? "Все площадки" : marketplaceName(n.marketplace)}</span>
                      {n.account_id && <span>· Кабинет: {n.account_id}</span>}
                      {n.product_id && <span>· Артикул площадки: {n.product_id}</span>}
                      {n.offer_id && <span>· Артикул продавца: {n.offer_id}</span>}
                    </div>

                    {n.hypothesis_text && (
                      <p className="text-xs text-[var(--color-on-surface)] whitespace-pre-wrap">{n.hypothesis_text}</p>
                    )}
                    {n.result_text && (
                      <p className="text-xs text-[var(--color-success)] bg-[var(--color-success-container)]/40 rounded-lg px-2.5 py-1.5">
                        Результат: {n.result_text}
                      </p>
                    )}
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
