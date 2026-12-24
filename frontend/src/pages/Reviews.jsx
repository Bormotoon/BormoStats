import { useState, useEffect, useCallback } from "react";
import { useSearchParams } from "react-router-dom";
import { request, safeCall } from "../utils/api.js";
import { formatAsOf, isSafeImageUrl, marketplaceName, numberFmt } from "../utils/formats.js";
import { Spinner } from "../components/StatusChip.jsx";
import {
  ArrowClockwise, Camera, ChatCircleText, Check, MagicWand, Note, PaperPlaneRight, PencilSimple, Plus, Star, Trash, Warning, X,
} from "@phosphor-icons/react";

const TABS = [
  { id: "reviews", label: "Отзывы" },
  { id: "auto", label: "Автоответы" },
  { id: "templates", label: "Шаблоны" },
];
const RATINGS = [5, 4, 3, 2, 1];
const PAGE = 30;
const AI_HISTORY_LIMITS = [5, 10, 20, 50];
const MODE_LABELS = {
  off: "Не отвечать",
  template: "Шаблон из списка",
  ai: "Генерация ИИ",
  llama_cpp: "Генерация llama.cpp",
};
const SYNC_STATUS = {
  ok: "собраны",
  unavailable: "нет доступа к методу",
  error: "ошибка",
  no_credentials: "нет ключа",
};
const SOURCE_LABELS = {
  manual: "вручную",
  auto_template: "автоответ, шаблон",
  auto_ai: "автоответ, ИИ",
  auto_llama_cpp: "автоответ, llama.cpp",
};

const buttonClass =
  "inline-flex items-center gap-1 px-3 py-1.5 rounded-full border border-[var(--color-outline-variant)] text-sm font-medium hover:bg-[var(--color-surface-container)] disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]";
const primaryClass =
  "inline-flex items-center gap-1 px-4 py-1.5 rounded-full bg-[var(--color-primary)] text-white text-sm font-medium disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]";
const searchClass =
  "px-2.5 py-1.5 rounded-lg bg-[var(--color-surface)] border border-[var(--color-outline-variant)] text-sm text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)]";

function TabButton({ active, onClick, children }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={`px-4 py-1.5 rounded-full text-sm font-medium transition-colors ${
        active ? "bg-[var(--color-primary)] text-white" : "text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
      }`}
    >
      {children}
    </button>
  );
}

export function Stars({ rating, size = 14 }) {
  return (
    <span className="inline-flex items-center gap-0.5" aria-label={`${rating} из 5`} role="img">
      {[1, 2, 3, 4, 5].map((n) => (
        <Star key={n} size={size} weight={n <= rating ? "fill" : "regular"} className={n <= rating ? "text-amber-500" : "text-[var(--color-outline-variant)]"} aria-hidden="true" />
      ))}
    </span>
  );
}

function errorText(error) {
  if (String(error).includes("ai_unavailable")) return "ИИ не настроен на сервере: задайте AI_API_URL и AI_API_KEY";
  return String(error);
}

// -- reviews --

function ReviewCard({ review, onReplied }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);

  const draft = async (source) => {
    setBusy(source);
    setError("");
    const res = await safeCall(() => request(`/api/v1/reviews/${review.marketplace}/${encodeURIComponent(review.review_id)}/draft`, { method: "POST", admin: true, body: { source } }));
    setBusy("");
    if (!res.ok) return setError(errorText(res.error));
    if (!res.data.text) return setError("Для этой оценки нет шаблонов — добавьте их на вкладке «Шаблоны»");
    setText(res.data.text);
    setOpen(true);
  };

  const send = async () => {
    setBusy("send");
    setError("");
    const res = await safeCall(() => request(`/api/v1/reviews/${review.marketplace}/${encodeURIComponent(review.review_id)}/reply`, { method: "POST", admin: true, body: { text } }));
    setBusy("");
    if (!res.ok) return setError(`Площадка не приняла ответ: ${res.error}`);
    setText("");
    setOpen(false);
    onReplied(res.data);
  };

  return (
    <article className="md3-card-elevated p-4 space-y-3">
      <header className="flex items-start gap-3">
        {isSafeImageUrl(review.image_url) ? (
          <img src={review.image_url} alt="" loading="lazy" referrerPolicy="no-referrer" className="h-16 w-12 rounded object-cover shrink-0" />
        ) : (
          <div className="h-16 w-12 rounded bg-[var(--color-surface-container)] shrink-0" aria-hidden="true" />
        )}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <Stars rating={review.rating} />
            <span className="text-xs font-semibold px-2 py-0.5 rounded-full bg-[var(--color-surface-container)]">{marketplaceName(review.marketplace)}</span>
            <span className="text-xs text-[var(--color-on-surface-variant)]">{formatAsOf(review.created_at)}</span>
            {review.user_name && <span className="text-xs text-[var(--color-on-surface-variant)]">{review.user_name}</span>}
            {review.photos > 0 && (
              <span className="inline-flex items-center gap-1 text-xs text-[var(--color-on-surface-variant)]"><Camera size={12} aria-hidden="true" /> {review.photos}</span>
            )}
          </div>
          <p className="text-sm font-medium mt-1 truncate">{review.product_name || review.product_id}</p>
          {review.offer_id && <p className="text-xs font-mono text-[var(--color-on-surface-variant)]">{review.offer_id}</p>}
        </div>
      </header>

      {review.has_text ? (
        <div className="text-sm space-y-1 whitespace-pre-line">
          {review.text && <p>{review.text}</p>}
          {review.pros && <p><span className="font-semibold">Достоинства: </span>{review.pros}</p>}
          {review.cons && <p><span className="font-semibold">Недостатки: </span>{review.cons}</p>}
        </div>
      ) : (
        <p className="text-sm italic text-[var(--color-on-surface-variant)]">Только оценка, без текста</p>
      )}

      {review.is_answered ? (
        <div className="rounded-lg bg-[var(--color-surface-container-low)] p-3 text-sm">
          <p className="text-xs font-semibold text-[var(--color-on-surface-variant)] mb-1 flex items-center gap-1">
            <Check size={12} aria-hidden="true" /> Ответ{review.reply_source ? ` (${SOURCE_LABELS[review.reply_source] || review.reply_source})` : ""}
          </p>
          <p className="whitespace-pre-line">{review.answer_text || "Ответ дан на площадке"}</p>
        </div>
      ) : (
        <div className="space-y-2">
          {review.reply_status === "failed" && (
            <p className="text-xs text-red-700 flex items-start gap-1"><Warning size={14} className="shrink-0" aria-hidden="true" /> Прошлый ответ не отправлен: {review.reply_error}</p>
          )}
          <div data-tour="reply" className="flex flex-wrap gap-2">
            <button type="button" className={buttonClass} disabled={!!busy} onClick={() => draft("ai")}>
              <MagicWand size={16} aria-hidden="true" /> {busy === "ai" ? "Генерирую…" : "Сгенерировать ИИ"}
            </button>
            <button type="button" className={buttonClass} disabled={!!busy} onClick={() => draft("template")}>
              <Note size={16} aria-hidden="true" /> Шаблон
            </button>
            <button type="button" className={buttonClass} disabled={!!busy} onClick={() => setOpen(true)}>
              <PencilSimple size={16} aria-hidden="true" /> Написать
            </button>
          </div>
          {open && (
            <div className="space-y-2">
              <textarea data-tour="message"
                value={text}
                onChange={(e) => setText(e.target.value)}
                maxLength={3000}
                rows={4}
                aria-label="Текст ответа"
                placeholder="Текст ответа покупателю"
                className="w-full px-3 py-2 rounded-lg border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm"
              />
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" className={primaryClass} disabled={!!busy || text.trim().length < 2} onClick={send}>
                  <PaperPlaneRight size={16} aria-hidden="true" /> {busy === "send" ? "Отправляю…" : `Отправить на ${marketplaceName(review.marketplace)}`}
                </button>
                <button type="button" className={buttonClass} disabled={!!busy} onClick={() => { setOpen(false); setText(""); }}>
                  <X size={16} aria-hidden="true" /> Отмена
                </button>
                <span className="text-xs text-[var(--color-on-surface-variant)]">{text.length} / 3000</span>
              </div>
            </div>
          )}
        </div>
      )}
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
    </article>
  );
}

function ReviewList({ summary, onChanged }) {
  const [searchParams] = useSearchParams();
  const marketplace = searchParams.get("marketplace") || "";
  const accountId = searchParams.get("accountId") || "";
  const [filters, setFilters] = useState({ status: "unanswered", has_text: "true", rating: "", q: "" });
  const [state, setState] = useState({ loading: true, items: [], total: 0, error: "" });
  const [offset, setOffset] = useState(0);

  const load = useCallback(
    (nextOffset = 0) => {
      setState((s) => ({ ...s, loading: true, error: "" }));
      const query = { ...filters, marketplace, account_id: accountId || undefined, limit: PAGE, offset: nextOffset };
      safeCall(() => request("/api/v1/reviews", { query, admin: true })).then((res) => {
        setOffset(nextOffset);
        setState((s) =>
          res.ok
            ? { loading: false, items: nextOffset ? [...s.items, ...res.data.items] : res.data.items, total: res.data.total, error: "" }
            : { loading: false, items: [], total: 0, error: res.error }
        );
      });
    },
    [filters, marketplace, accountId]
  );

  useEffect(() => { load(0); }, [load]);

  const set = (key) => (e) => setFilters((f) => ({ ...f, [key]: e.target.value }));
  const replaced = (updated) => {
    setState((s) => ({
      ...s,
      items: filters.status === "unanswered" ? s.items.filter((r) => r.review_id !== updated.review_id) : s.items.map((r) => (r.review_id === updated.review_id ? updated : r)),
      total: filters.status === "unanswered" ? s.total - 1 : s.total,
    }));
    onChanged();
  };

  return (
    <div className="space-y-4">
      <div data-tour="filters" className="flex flex-wrap items-end gap-3 p-3 rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)]">
        <label className="flex flex-col gap-1 text-xs font-semibold text-[var(--color-on-surface-variant)]">
          Статус
          <select value={filters.status} onChange={set("status")}>
            <option value="unanswered">Без ответа</option>
            <option value="answered">С ответом</option>
            <option value="all">Все</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs font-semibold text-[var(--color-on-surface-variant)]">
          Текст
          <select value={filters.has_text} onChange={set("has_text")}>
            <option value="true">С текстом ({numberFmt(summary?.unanswered_with_text || 0)} без ответа)</option>
            <option value="false">Только оценка ({numberFmt(summary?.unanswered_without_text || 0)} без ответа)</option>
            <option value="">Все</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs font-semibold text-[var(--color-on-surface-variant)]">
          Оценка
          <select value={filters.rating} onChange={set("rating")}>
            <option value="">Все</option>
            {RATINGS.map((r) => <option key={r} value={r}>{"★".repeat(r)}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs font-semibold text-[var(--color-on-surface-variant)] flex-1 min-w-[180px]">
          Поиск
          <input type="search" value={filters.q} onChange={set("q")} placeholder="Артикул, товар или слово из отзыва" className={searchClass} />
        </label>
      </div>

      {state.error && <div role="alert" className="md3-card-elevated p-3 border-l-4 border-red-500 text-sm text-red-700">{state.error}</div>}
      <p className="text-xs text-[var(--color-on-surface-variant)]">Найдено: {numberFmt(state.total)}</p>
      {!state.loading && !state.items.length && !state.error && (
        <div className="rounded-xl border border-dashed border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] text-center py-12 px-4 text-sm">
          Отзывов нет. Отзывы собираются каждые 15 минут.
        </div>
      )}
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-3">
        {state.items.map((review) => (
          <ReviewCard key={`${review.marketplace}:${review.review_id}`} review={review} onReplied={replaced} />
        ))}
      </div>
      {state.loading && <Spinner />}
      {!state.loading && state.items.length < state.total && (
        <div className="flex justify-center">
          <button data-tour="more" type="button" className={buttonClass} onClick={() => load(offset + PAGE)}>Показать ещё</button>
        </div>
      )}
    </div>
  );
}

function AiReplyHistoryCard({ item, onUpdated, onDeleted }) {
  const [editing, setEditing] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [text, setText] = useState(item.reply_text);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    setText(item.reply_text);
  }, [item.reply_text]);

  const saveEdit = async () => {
    setBusy("edit");
    setError("");
    const res = await safeCall(() =>
      request(`/api/v1/reviews/${item.marketplace}/${encodeURIComponent(item.review_id)}/reply`, {
        method: "PUT",
        admin: true,
        body: { text },
      })
    );
    setBusy("");
    if (!res.ok) return setError(`Не удалось обновить ответ: ${res.error}`);
    setEditing(false);
    onUpdated(item, res.data);
  };

  const removeReply = async () => {
    setBusy("delete");
    setError("");
    const res = await safeCall(() =>
      request(`/api/v1/reviews/${item.marketplace}/${encodeURIComponent(item.review_id)}/reply`, {
        method: "DELETE",
        admin: true,
      })
    );
    setBusy("");
    if (!res.ok) return setError(`Не удалось удалить ответ: ${res.error}`);
    setConfirmDelete(false);
    onDeleted(item);
  };

  return (
    <article className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface)] p-3.5 space-y-3">
      <header className="flex items-start gap-3">
        {isSafeImageUrl(item.image_url) ? (
          <img
            src={item.image_url}
            alt=""
            loading="lazy"
            referrerPolicy="no-referrer"
            className="h-12 w-10 rounded object-cover shrink-0 border border-[var(--color-outline-variant)]/50"
          />
        ) : (
          <div
            className="h-12 w-10 rounded bg-[var(--color-surface-container)] shrink-0"
            aria-hidden="true"
          />
        )}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
            <Stars rating={item.rating} size={13} />
            <span className="text-xs font-semibold px-2 py-0.5 rounded-full bg-[var(--color-surface-container)]">
              {marketplaceName(item.marketplace)}
            </span>
            {item.replied_at && (
              <span className="text-xs text-[var(--color-on-surface-variant)]">
                Отправлено {formatAsOf(item.replied_at)}
              </span>
            )}
            {item.user_name && (
              <span className="text-xs text-[var(--color-on-surface-variant)]">{item.user_name}</span>
            )}
          </div>
          <p className="text-sm font-medium mt-1 truncate" title={item.product_name || item.product_id}>
            {item.product_name || item.product_id}
          </p>
          {item.offer_id && (
            <p className="text-xs font-mono text-[var(--color-on-surface-variant)]">{item.offer_id}</p>
          )}
        </div>
      </header>

      <div className="rounded-lg bg-[var(--color-surface-container-low)]/60 px-3 py-2 text-sm space-y-1">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--color-on-surface-variant)]">
          Отзыв клиента
        </p>
        {item.has_text ? (
          <div className="space-y-1 whitespace-pre-line">
            {item.text && <p>{item.text}</p>}
            {item.pros && (
              <p>
                <span className="font-semibold">Достоинства: </span>
                {item.pros}
              </p>
            )}
            {item.cons && (
              <p>
                <span className="font-semibold">Недостатки: </span>
                {item.cons}
              </p>
            )}
          </div>
        ) : (
          <p className="italic text-[var(--color-on-surface-variant)]">Только оценка, без текста</p>
        )}
      </div>

      <div className="rounded-lg bg-[var(--color-surface-container-low)] p-3 text-sm space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-xs font-semibold text-[var(--color-on-surface-variant)] flex items-center gap-1.5">
            <MagicWand size={13} aria-hidden="true" />
            Ответ ИИ ({SOURCE_LABELS[item.reply_source] || item.reply_source})
            {item.edited_by && (
              <span className="font-normal text-[11px] px-1.5 py-0.5 rounded bg-[var(--color-surface-container)]">
                отредактирован
              </span>
            )}
          </p>
          {!editing && !confirmDelete && (
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                className={buttonClass}
                disabled={!!busy || !item.can_edit}
                onClick={() => {
                  setText(item.reply_text);
                  setEditing(true);
                  setError("");
                }}
              >
                <PencilSimple size={14} aria-hidden="true" /> Редактировать
              </button>
              <button
                type="button"
                className={`${buttonClass} ${item.can_delete ? "text-red-700 hover:bg-red-50" : ""}`}
                disabled={!!busy || !item.can_delete}
                title={item.can_delete ? "Удалить ответ с площадки" : item.delete_unsupported_reason}
                onClick={() => {
                  setConfirmDelete(true);
                  setError("");
                }}
              >
                <Trash size={14} aria-hidden="true" /> Удалить
              </button>
            </div>
          )}
        </div>

        {editing ? (
          <div className="space-y-2">
            <textarea
              value={text}
              onChange={(e) => setText(e.target.value)}
              maxLength={3000}
              rows={4}
              aria-label="Редактировать ответ ИИ"
              className="w-full px-3 py-2 rounded-lg border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm"
            />
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className={primaryClass}
                disabled={!!busy || text.trim().length < 2}
                onClick={saveEdit}
              >
                <Check size={15} aria-hidden="true" />
                {busy === "edit" ? "Сохраняю…" : `Сохранить на ${marketplaceName(item.marketplace)}`}
              </button>
              <button
                type="button"
                className={buttonClass}
                disabled={!!busy}
                onClick={() => {
                  setEditing(false);
                  setText(item.reply_text);
                  setError("");
                }}
              >
                <X size={15} aria-hidden="true" /> Отмена
              </button>
              <span className="text-xs text-[var(--color-on-surface-variant)]">{text.length} / 3000</span>
            </div>
          </div>
        ) : (
          <p className="whitespace-pre-line">{item.reply_text}</p>
        )}

        {confirmDelete && (
          <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-[var(--color-outline-variant)]/50">
            <span className="text-xs text-red-700 font-medium">
              Удалить опубликованный ответ с {marketplaceName(item.marketplace)}?
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-full bg-red-600 text-white text-xs font-medium hover:bg-red-700 disabled:opacity-50"
                disabled={!!busy}
                onClick={removeReply}
              >
                <Trash size={13} aria-hidden="true" /> {busy === "delete" ? "Удаляю…" : "Да, удалить"}
              </button>
              <button
                type="button"
                className={buttonClass}
                disabled={!!busy}
                onClick={() => setConfirmDelete(false)}
              >
                Отмена
              </button>
            </div>
          </div>
        )}
      </div>

      {error && (
        <p role="alert" className="text-xs text-red-700 flex items-start gap-1">
          <Warning size={14} className="shrink-0 mt-0.5" aria-hidden="true" /> {error}
        </p>
      )}
    </article>
  );
}

function AiReplyHistory({ onChanged }) {
  const [searchParams] = useSearchParams();
  const marketplace = searchParams.get("marketplace") || "";
  const accountId = searchParams.get("accountId") || "";
  const [limit, setLimit] = useState(5);
  const [state, setState] = useState({ loading: true, items: [], total: 0, error: "" });

  const load = useCallback(() => {
    setState((s) => ({ ...s, loading: true, error: "" }));
    const query = {
      limit,
      offset: 0,
      marketplace: marketplace || undefined,
      account_id: accountId || undefined,
    };
    safeCall(() => request("/api/v1/reviews/ai-history", { query, admin: true })).then((res) => {
      setState(
        res.ok
          ? { loading: false, items: res.data.items || [], total: res.data.total || 0, error: "" }
          : { loading: false, items: [], total: 0, error: res.error }
      );
    });
  }, [limit, marketplace, accountId]);

  useEffect(() => {
    load();
  }, [load]);

  const handleUpdated = (oldItem, updatedReview) => {
    setState((s) => ({
      ...s,
      items: s.items.map((x) =>
        x.marketplace === oldItem.marketplace && x.review_id === oldItem.review_id
          ? {
              ...x,
              reply_text: updatedReview.answer_text || x.reply_text,
              replied_at: updatedReview.replied_at || x.replied_at,
              edited_by: "manual",
            }
          : x
      ),
    }));
    onChanged?.();
  };

  const handleDeleted = (removed) => {
    setState((s) => ({
      ...s,
      items: s.items.filter(
        (x) => !(x.marketplace === removed.marketplace && x.review_id === removed.review_id)
      ),
      total: Math.max(0, s.total - 1),
    }));
    onChanged?.();
  };

  return (
    <section className="md3-card-elevated p-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold">История отправленных ответов ИИ</h3>
          <p className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
            Последние опубликованные ответы от ИИ ({numberFmt(state.total)} всего). Можно проверить текст, отредактировать или удалить с площадки.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="inline-flex items-center gap-2 text-xs font-medium text-[var(--color-on-surface-variant)]">
            Показывать:
            <select
              aria-label="Количество ответов ИИ в истории"
              value={limit}
              onChange={(e) => setLimit(Number(e.target.value))}
              className="select-compact"
            >
              {AI_HISTORY_LIMITS.map((n) => (
                <option key={n} value={n}>
                  {n} последних
                </option>
              ))}
            </select>
          </label>
          <button type="button" className={buttonClass} onClick={load} disabled={state.loading}>
            <ArrowClockwise size={14} aria-hidden="true" /> Обновить
          </button>
        </div>
      </div>

      {state.error && (
        <div role="alert" className="rounded-lg border-l-4 border-red-500 bg-red-50/70 p-3 text-sm text-red-700">
          {state.error}
        </div>
      )}

      {state.loading && <Spinner />}

      {!state.loading && !state.items.length && !state.error && (
        <div className="rounded-xl border border-dashed border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] text-center py-8 px-4 text-sm">
          Отправленных ответов от ИИ пока нет. Как только автоответчик опубликует ответы, они появятся здесь.
        </div>
      )}

      {!state.loading && state.items.length > 0 && (
        <div className="space-y-3">
          {state.items.map((item) => (
            <AiReplyHistoryCard
              key={`${item.marketplace}:${item.account_id}:${item.review_id}`}
              item={item}
              onUpdated={handleUpdated}
              onDeleted={handleDeleted}
            />
          ))}
        </div>
      )}
    </section>
  );
}

// -- auto replies --

function AutoReplies({ summary, onChanged }) {
  const [settings, setSettings] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    safeCall(() => request("/api/v1/reviews/settings", { admin: true })).then((res) =>
      setSettings(
        res.ok
          ? res.data
          : {
              auto_enabled: false,
              llama_cpp_enabled: false,
              auto_with_text_enabled: false,
              modes: {},
              text_modes: {},
            }
      )
    );
  }, []);

  if (!settings) return <Spinner />;

  const save = async (next) => {
    setSettings(next);
    setBusy(true);
    const res = await safeCall(() => request("/api/v1/reviews/settings", { method: "PUT", admin: true, body: next }));
    setBusy(false);
    setMessage(res.ok ? "Сохранено" : res.error);
    if (res.ok) setSettings(res.data);
  };

  const allOff = (map) => RATINGS.every((r) => !map?.[String(r)] || map[String(r)] === "off");
  const fillLlamaCpp = (map) =>
    Object.fromEntries(
      RATINGS.map((r) => [String(r), !map?.[String(r)] || map[String(r)] === "off" ? "llama_cpp" : map[String(r)]])
    );

  const toggleLlamaCpp = (checked) => {
    const next = { ...settings, llama_cpp_enabled: checked };
    if (checked) {
      if (allOff(settings.modes)) next.modes = fillLlamaCpp(settings.modes);
      if (settings.auto_with_text_enabled && allOff(settings.text_modes)) {
        next.text_modes = fillLlamaCpp(settings.text_modes);
      }
    }
    save(next);
  };

  const toggleAutoWithText = (checked) => {
    const next = { ...settings, auto_with_text_enabled: checked };
    if (checked && settings.llama_cpp_enabled && allOff(settings.text_modes)) {
      next.text_modes = fillLlamaCpp(settings.text_modes);
    }
    save(next);
  };

  const usesAi =
    Object.values(settings.modes || {}).includes("ai") ||
    (settings.auto_with_text_enabled && Object.values(settings.text_modes || {}).includes("ai"));
  const usesLlamaCpp =
    settings.llama_cpp_enabled ||
    Object.values(settings.modes || {}).includes("llama_cpp") ||
    (settings.auto_with_text_enabled && Object.values(settings.text_modes || {}).includes("llama_cpp"));

  return (
    <div className="space-y-4">
      <section className="md3-card-elevated p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold">Автоответы на отзывы</h3>
            <p className="text-xs text-[var(--color-on-surface-variant)] mt-1 max-w-2xl">
              Отзывы без текста и (при включённой опции) отзывы с комментариями получают ответ автоматически при сборе
              отзывов (раз в 15 минут): шаблон из списка этой оценки или генерация ИИ / llama.cpp с учётом оценки и
              текста комментария.
            </p>
          </div>
          <label data-tour="enabled" className="inline-flex items-center gap-2 text-sm font-semibold cursor-pointer">
            <input
              type="checkbox"
              className="h-5 w-5 accent-[var(--color-primary)]"
              checked={settings.auto_enabled}
              disabled={busy}
              onChange={(e) => save({ ...settings, auto_enabled: e.target.checked })}
            />
            Автоответы включены
          </label>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-2 border-t border-[var(--color-outline-variant)]/50">
          <div className="rounded-lg border border-[var(--color-outline-variant)] p-3 space-y-1.5">
            <label data-tour="localModel" className="inline-flex items-center gap-2 text-sm font-semibold cursor-pointer">
              <input
                type="checkbox"
                className="h-4 w-4 accent-[var(--color-primary)]"
                checked={!!settings.llama_cpp_enabled}
                disabled={busy}
                onChange={(e) => toggleLlamaCpp(e.target.checked)}
              />
              Автоответы на основе llama.cpp
            </label>
            <p className="text-xs text-[var(--color-on-surface-variant)]">
              {summary?.llama_cpp_available
                ? `Сервер llama.cpp подключён${summary?.llama_cpp_model ? ` (${summary.llama_cpp_model})` : ""}`
                : "Укажите LLAMA_CPP_URL на сервере"}
            </p>
          </div>

          <div className="rounded-lg border border-[var(--color-outline-variant)] p-3 space-y-1.5">
            <label data-tour="withText" className="inline-flex items-center gap-2 text-sm font-semibold cursor-pointer">
              <input
                type="checkbox"
                className="h-4 w-4 accent-[var(--color-primary)]"
                checked={!!settings.auto_with_text_enabled}
                disabled={busy}
                onChange={(e) => toggleAutoWithText(e.target.checked)}
              />
              Отвечать автоматически на отзывы с комментариями
            </label>
            <p className="text-xs text-[var(--color-on-surface-variant)]">
              llama.cpp формирует ответ с учётом и поставленной оценки (1–5), и текста комментария / достоинств / недостатков.
            </p>
          </div>
        </div>

        <div data-tour="scale" className="overflow-x-auto">
          <table className="w-full max-w-2xl text-sm">
            <thead>
              <tr className="text-[var(--color-on-surface-variant)] border-b border-[var(--color-outline-variant)]">
                <th className="text-left py-2 font-medium">Оценка</th>
                <th className="text-left py-2 font-medium">Без комментария (только оценка)</th>
                <th className="text-left py-2 font-medium">С комментарием</th>
              </tr>
            </thead>
            <tbody>
              {RATINGS.map((r) => (
                <tr key={r} className="border-b border-[var(--color-outline-variant)]/50">
                  <td className="py-2"><Stars rating={r} /></td>
                  <td className="py-2 pr-3">
                    <select
                      aria-label={`Ответ на оценку ${r}`}
                      value={settings.modes?.[String(r)] || "off"}
                      disabled={busy}
                      onChange={(e) => save({ ...settings, modes: { ...settings.modes, [String(r)]: e.target.value } })}
                      className="select-compact"
                    >
                      {Object.entries(MODE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  </td>
                  <td className="py-2">
                    <select
                      aria-label={`Ответ на оценку ${r} с текстом`}
                      value={settings.text_modes?.[String(r)] || "off"}
                      disabled={busy || !settings.auto_with_text_enabled}
                      onChange={(e) =>
                        save({ ...settings, text_modes: { ...settings.text_modes, [String(r)]: e.target.value } })
                      }
                      className="select-compact"
                    >
                      {Object.entries(MODE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {usesLlamaCpp && !summary?.llama_cpp_available && (
          <p className="flex items-start gap-2 text-xs text-amber-800 dark:text-amber-300">
            <Warning size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
            Сервер llama.cpp не настроен (LLAMA_CPP_URL): оценки с режимом «Генерация llama.cpp» не получат ответ, пока он не будет настроен.
          </p>
        )}
        {usesAi && !summary?.ai_available && (
          <p className="flex items-start gap-2 text-xs text-amber-800 dark:text-amber-300">
            <Warning size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
            ИИ не настроен на сервере (AI_API_URL, AI_API_KEY): оценки с режимом «Генерация ИИ» не получат ответ, пока он не
            будет настроен. Выберите для них «Шаблон из списка» или настройте ИИ.
          </p>
        )}
        {!settings.auto_enabled && <p className="text-xs text-[var(--color-on-surface-variant)]">Сейчас выключены: ни один ответ не отправляется автоматически.</p>}
        {message && <p className="text-xs" role="status">{message}</p>}
        <p className="text-xs text-[var(--color-on-surface-variant)]">
          Автоответ уходит только на отзывы не старше 30 дней и не больше 100 за один сбор. Отправленные ответы видны на вкладке
          «Отзывы» со статусом «С ответом».
        </p>
      </section>
      <AiReplyHistory onChanged={onChanged} />
    </div>
  );
}

// -- templates --

function TemplateRow({ template, onSaved, onDeleted }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(template.text);
  const [error, setError] = useState("");

  const save = async () => {
    const res = await safeCall(() => request(`/api/v1/reviews/templates/${template.template_id}`, { method: "PUT", admin: true, body: { text } }));
    if (!res.ok) return setError(res.error);
    setEditing(false);
    onSaved(res.data);
  };
  const remove = async () => {
    const res = await safeCall(() => request(`/api/v1/reviews/templates/${template.template_id}`, { method: "DELETE", admin: true }));
    if (!res.ok) return setError(res.error);
    onDeleted(template.template_id);
  };

  return (
    <li className="py-2 space-y-1">
      {editing ? (
        <div className="space-y-2">
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} maxLength={3000} aria-label="Текст шаблона" className="w-full px-3 py-2 rounded-lg border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm" />
          <div className="flex gap-2">
            <button type="button" className={primaryClass} disabled={text.trim().length < 2} onClick={save}>Сохранить</button>
            <button type="button" className={buttonClass} onClick={() => { setEditing(false); setText(template.text); }}>Отмена</button>
          </div>
        </div>
      ) : (
        <div className="flex items-start gap-2">
          <p className="text-sm flex-1 whitespace-pre-line">{template.text}</p>
          <button type="button" onClick={() => setEditing(true)} aria-label="Изменить шаблон" className="p-1.5 rounded-lg hover:bg-[var(--color-surface-container)]"><PencilSimple size={14} /></button>
          <button type="button" onClick={remove} aria-label="Удалить шаблон" className="p-1.5 rounded-lg hover:bg-red-50 text-red-500"><Trash size={14} /></button>
        </div>
      )}
      {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
    </li>
  );
}

function NewTemplate({ kind, rating, onCreated }) {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [error, setError] = useState("");
  const create = async () => {
    const res = await safeCall(() => request("/api/v1/reviews/templates", { method: "POST", admin: true, body: { kind, rating, text } }));
    if (!res.ok) return setError(res.error);
    setText("");
    setOpen(false);
    onCreated(res.data);
  };
  if (!open) {
    return <button type="button" className={buttonClass} onClick={() => setOpen(true)}><Plus size={14} aria-hidden="true" /> Добавить шаблон</button>;
  }
  return (
    <div className="space-y-2">
      <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} maxLength={3000} aria-label="Новый шаблон" placeholder="Например: Спасибо, {имя}! Рады, что {товар} вам понравился." className="w-full px-3 py-2 rounded-lg border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm" />
      <div className="flex gap-2">
        <button type="button" className={primaryClass} disabled={text.trim().length < 2} onClick={create}>Добавить</button>
        <button type="button" className={buttonClass} onClick={() => setOpen(false)}>Отмена</button>
      </div>
      {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
    </div>
  );
}

function Templates() {
  const [kind, setKind] = useState("no_text");
  const [templates, setTemplates] = useState(null);

  useEffect(() => {
    safeCall(() => request("/api/v1/reviews/templates", { admin: true })).then((res) => setTemplates(res.ok ? res.data : []));
  }, []);

  if (!templates) return <Spinner />;

  return (
    <div className="space-y-4">
      <div data-tour="templates" className="flex flex-wrap items-center gap-2">
        <TabButton active={kind === "no_text"} onClick={() => setKind("no_text")}>Для отзывов без текста</TabButton>
        <TabButton active={kind === "text"} onClick={() => setKind("text")}>Для отзывов с текстом</TabButton>
      </div>
      <p className="text-xs text-[var(--color-on-surface-variant)]">
        {kind === "no_text"
          ? "Из этих шаблонов автоответ выбирает случайный для оценки отзыва. "
          : "Эти шаблоны подставляются кнопкой «Шаблон» в отзыве с текстом — перед отправкой текст можно поправить. "}
        В тексте можно использовать {"{имя}"} — имя покупателя и {"{товар}"} — название товара.
      </p>
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
        {RATINGS.map((rating) => {
          const list = templates.filter((t) => t.kind === kind && t.rating === rating);
          return (
            <section data-tour="star" key={rating} className="md3-card-elevated p-4">
              <h3 className="flex items-center gap-2 text-sm font-semibold mb-1"><Stars rating={rating} /> <span className="text-[var(--color-on-surface-variant)] font-normal">{list.length} шт.</span></h3>
              <ul className="divide-y divide-[var(--color-outline-variant)] mb-3">
                {list.map((t) => (
                  <TemplateRow
                    key={t.template_id}
                    template={t}
                    onSaved={(saved) => setTemplates((prev) => prev.map((x) => (x.template_id === saved.template_id ? saved : x)))}
                    onDeleted={(id) => setTemplates((prev) => prev.filter((x) => x.template_id !== id))}
                  />
                ))}
                {!list.length && <li className="py-2 text-sm text-[var(--color-on-surface-variant)]">Шаблонов нет</li>}
              </ul>
              <NewTemplate kind={kind} rating={rating} onCreated={(t) => setTemplates((prev) => [...prev, t])} />
            </section>
          );
        })}
      </div>
    </div>
  );
}

// -- page --

function SyncStatus({ summary, onSync, syncing }) {
  return (
    <div data-tour="sync" className="flex flex-wrap items-center gap-3 text-xs text-[var(--color-on-surface-variant)]">
      {(summary?.sync || []).map((s) => (
        <span key={`${s.marketplace}:${s.account_id}`} className={`inline-flex items-center gap-1 ${s.status === "ok" ? "" : "text-amber-800 dark:text-amber-300"}`} title={s.message}>
          {s.status !== "ok" && <Warning size={12} aria-hidden="true" />}
          {marketplaceName(s.marketplace)}: {SYNC_STATUS[s.status] || s.status}
          {s.synced_at ? ` ${formatAsOf(s.synced_at)}` : ""}
          {s.status === "unavailable" && s.marketplace === "ozon" ? " — отзывы Ozon доступны по API с подпиской Premium Plus" : ""}
        </span>
      ))}
      {!summary?.sync?.length && <span>Отзывы ещё не собирались — первый сбор в течение 15 минут.</span>}
      <button type="button" className={buttonClass} onClick={onSync} disabled={syncing}>
        <ArrowClockwise size={14} aria-hidden="true" /> {syncing ? "Собираю…" : "Собрать сейчас"}
      </button>
    </div>
  );
}

export default function Reviews() {
  const [tab, setTab] = useState("reviews");
  const [summary, setSummary] = useState(null);
  const [syncing, setSyncing] = useState(false);

  const loadSummary = useCallback(() => {
    safeCall(() => request("/api/v1/reviews/summary", { admin: true })).then((res) => res.ok && setSummary(res.data));
  }, []);
  useEffect(() => { loadSummary(); }, [loadSummary]);

  const sync = async () => {
    setSyncing(true);
    await safeCall(() => request("/api/v1/reviews/sync", { method: "POST", admin: true }));
    // the worker needs a little while; refresh the status afterwards
    setTimeout(() => { loadSummary(); setSyncing(false); }, 20_000);
  };

  return (
    <div className="space-y-4">
      <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-3 gap-3">
        <div className="md3-card-elevated p-4">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--color-on-surface-variant)]">Без ответа, с текстом</p>
          <p className="mt-2 text-2xl font-bold flex items-center gap-2"><ChatCircleText size={22} aria-hidden="true" /> {numberFmt(summary?.unanswered_with_text || 0)}</p>
          <p className="mt-1 text-xs text-[var(--color-on-surface-variant)]">ждут вашего ответа</p>
        </div>
        <div className="md3-card-elevated p-4">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--color-on-surface-variant)]">Без ответа, только оценка</p>
          <p className="mt-2 text-2xl font-bold flex items-center gap-2"><Star size={22} aria-hidden="true" /> {numberFmt(summary?.unanswered_without_text || 0)}</p>
          <p className="mt-1 text-xs text-[var(--color-on-surface-variant)]">можно отдать автоответам</p>
        </div>
        <div className="md3-card-elevated p-4 col-span-2 md:col-span-1">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-[var(--color-on-surface-variant)]">Отправлено сегодня</p>
          <p className="mt-2 text-2xl font-bold flex items-center gap-2"><PaperPlaneRight size={22} aria-hidden="true" /> {numberFmt(summary?.sent_today || 0)}</p>
          <p className="mt-1 text-xs text-[var(--color-on-surface-variant)]">ответов из BormoStats</p>
        </div>
      </div>
      <SyncStatus summary={summary} onSync={sync} syncing={syncing} />
      <div data-tour="tabs" className="flex flex-wrap gap-2">
        {TABS.map((t) => <TabButton key={t.id} active={tab === t.id} onClick={() => setTab(t.id)}>{t.label}</TabButton>)}
      </div>
      {tab === "reviews" && <ReviewList summary={summary} onChanged={loadSummary} />}
      {tab === "auto" && <AutoReplies summary={summary} onChanged={loadSummary} />}
      {tab === "templates" && <Templates />}
    </div>
  );
}
