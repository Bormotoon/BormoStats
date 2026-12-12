import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { CaretDown, GraduationCap, Play } from "@phosphor-icons/react";
import { useI18n } from "../utils/i18n.jsx";
import "./help.css";

const PageTour = lazy(() => import("./PageTour.jsx"));
const HIDDEN_KEY = "bormostats_hide_page_tours";

export function useHelpPreference() {
  const [visible, setVisible] = useState(() => {
    try {
      return localStorage.getItem(HIDDEN_KEY) !== "1";
    } catch {
      return true;
    }
  });

  function changeVisibility(show) {
    setVisible(show);
    try {
      if (show) localStorage.removeItem(HIDDEN_KEY);
      else localStorage.setItem(HIDDEN_KEY, "1");
    } catch {
      // Storage can be disabled. The choice still applies while the app stays open.
    }
  }
  return [visible, changeVisibility];
}

function ClosePrompt({ ru, onCancel, onConfirm }) {
  const modal = useRef(null);
  const [hide, setHide] = useState(false);

  useEffect(() => {
    const dialog = modal.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);

  return (
    <dialog ref={modal} className="help-dialog" aria-labelledby="help-question" onCancel={onCancel}>
      <div className="help-heading">
        <GraduationCap size={26} weight="duotone" aria-hidden />
        <h2 id="help-question">{ru ? "Закрыть обучение?" : "Close the tour menu?"}</h2>
      </div>
      <p>{ru ? "Можно просто свернуть меню или скрыть кнопку обучения в этом браузере." : "Collapse the menu or hide the tour button in this browser."}</p>
      <label>
        <input type="checkbox" checked={hide} onChange={(e) => setHide(e.target.checked)} />
        {ru ? "Больше не показывать кнопку обучения ни на одной странице" : "Hide the tour button on all pages"}
      </label>
      <p className="help-note">{ru ? "Вернуть кнопку можно в настройках бокового меню. Выбор действует в этом браузере." : "Restore it in Settings in the sidebar. This choice applies to this browser."}</p>
      <div className="flex justify-end gap-2">
        <button className="help-secondary" onClick={onCancel}>{ru ? "Отмена" : "Cancel"}</button>
        <button className="help-primary" onClick={() => onConfirm(hide)}>
          {hide ? (ru ? "Скрыть кнопку" : "Hide button") : (ru ? "Закрыть" : "Close")}
        </button>
      </div>
    </dialog>
  );
}

export default function PageHelp({ page, onHide }) {
  const { t, lang } = useI18n();
  const ru = lang === "ru";
  const [mode, setMode] = useState("button");
  const button = useRef(null);
  const panel = useRef(null);
  const start = useRef(null);
  const expanded = mode !== "button";
  const title = page === "login" ? (ru ? "Вход" : "Sign in") : t("pageTitles." + page);

  function collapse() {
    setMode("button");
    requestAnimationFrame(() => button.current?.focus({ preventScroll: true }));
  }

  useEffect(() => {
    if (mode !== "menu") return;
    start.current?.focus({ preventScroll: true });
    const outside = (e) => {
      if (!panel.current?.contains(e.target)) setMode("button");
    };
    const escape = (e) => {
      if (e.key === "Escape") collapse();
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [mode]);

  if (mode === "tour") {
    return createPortal(
      <Suspense fallback={<button className="help-loading" onClick={collapse}>{ru ? "Загрузка…" : "Loading…"}</button>}>
        <PageTour page={page} title={title} lang={lang} onStop={collapse} />
      </Suspense>,
      document.body,
    );
  }

  return createPortal(
    <>
      <div ref={panel} className="page-help" data-expanded={expanded}>
        {!expanded ? (
          <button ref={button} className="help-open" onClick={() => setMode("menu")} aria-expanded="false">
            <GraduationCap size={23} weight="duotone" aria-hidden />
            {ru ? "Пройти обучение" : "Take a tour"}
          </button>
        ) : (
          <div className="help-menu" role="group" aria-label={title}>
            <div className="help-heading">
              <GraduationCap size={26} weight="duotone" aria-hidden />
              <div>
                <span>{ru ? "Обучение" : "Page tour"}</span>
                <h2>{title}</h2>
              </div>
              <button onClick={collapse} className="help-collapse" aria-label={ru ? "Свернуть" : "Collapse"}>
                <CaretDown size={16} aria-hidden />
              </button>
            </div>
            <button ref={start} className="help-primary" onClick={() => setMode("tour")}>
              <Play size={16} weight="fill" aria-hidden />
              {ru ? "Пройти обучение по странице" : "Start this page tour"}
            </button>
            <button className="help-secondary" onClick={() => setMode("confirm")}>{ru ? "Закрыть" : "Close"}</button>
          </div>
        )}
      </div>
      {mode === "confirm" && (
        <ClosePrompt ru={ru} onCancel={() => setMode("menu")} onConfirm={(hide) => hide ? onHide() : collapse()} />
      )}
    </>,
    document.body,
  );
}
