import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Guide } from "../../vendor/guide.js";
import "../../vendor/guide.js/guide.css";
import "./tour.css";
import { pageSteps } from "./steps.js";

const theme = {
  width: 364, fontFamily: "var(--font-sans)", borderRadius: 18,
  textColor: "#172d33", secondaryTextColor: "#425e66", borderColor: "#d7e6ea",
  brandColor: "#1d5e6b", nextButtonColor: "#1d5e6b", nextButtonHoverColor: "#124c57",
  nextButtonBorderColor: "#1d5e6b", nextButtonRadius: 10, prevButtonRadius: 10,
  prevButtonColor: "#edf4f5", prevButtonTextColor: "#1d5e6b", prevButtonHoverColor: "#e1ecef",
  overlayColor: "#071e27", overlayColorOpacity: 50, boxShadow: "0 16px 54px #001c2838",
};

function makeTour(page, title, lang) {
  const ru = lang === "ru";
  // Snapshot the active tab and the controls allowed by the user's role.
  const steps = [];
  for (const [anchor, name, text, enName, enText] of pageSteps(page)) {
    const pivotSelector = '[data-tour="' + anchor + '"]';
    const target = document.querySelector(pivotSelector);
    if (!target || !target.getClientRects().length || target.getBoundingClientRect().right <= 0) continue;
    steps.push({
      id: anchor, pivotSelector, title: (ru ? name : enName) || title,
      description: ru ? text : enText, isClosable: true, progression: "progressButton",
    });
  }
  steps.forEach((step, i) => {
    const last = i === steps.length - 1;
    step.configuration = {
      type: "pointer", progressType: "text",
      primaryButton: last ? { text: ru ? "Готово" : "Finish" } : { text: ru ? "Далее" : "Next", icon: "ArrowRight" },
      previousButton: { show: i > 0, text: ru ? "Назад" : "Back" },
    };
  });
  return { id: page, title, steps, configuration: { theme } };
}

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const easing = "cubic-bezier(.35, 0, .25, 1)";

function moveSpotlight() {
  if (reducedMotion() || !CSS.supports("d", 'path("M0 0")')) return;
  const path = document.querySelector(".page-tour-overlay path");
  if (!path) return;
  // Hold the current cutout while Guide measures the target. An implicit end
  // frame follows Guide's own path, including any scroll during the transition.
  const d = getComputedStyle(path).d;
  path.getAnimations().forEach((animation) => animation.cancel());
  path.animate([{ d, offset: 0 }, {}], { delay: 40, duration: 620, fill: "backwards", easing });
}

function StepProgress({ lang, index, total }) {
  const marker = useRef(null);
  const previous = useRef(index);
  useLayoutEffect(() => {
    const direction = Math.sign(index - previous.current);
    previous.current = index;
    if (reducedMotion()) return;
    const card = marker.current?.closest(".guide-popover");
    if (!card) return;
    const entry = card.animate([
      { opacity: 0, transform: `translate(${direction * 14}px, 9px)` },
      { opacity: 1, transform: "none" },
    ], { delay: direction ? 160 : 80, duration: 500, fill: "backwards", easing });
    return () => entry.cancel();
  }, [index]);

  // The tour lives outside #root. Keep keyboard focus on its controls.
  useEffect(() => {
    const card = marker.current?.closest(".guide-popover");
    if (!card) return;
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-modal", "true");
    card.setAttribute("aria-labelledby", "tour-title");
    card.setAttribute("aria-describedby", "tour-description");
    const titleEl = card.querySelector(".guide-popover-title");
    if (titleEl) titleEl.id = "tour-title";
    const contentEl = card.querySelector(".guide-popover-content");
    if (contentEl) contentEl.id = "tour-description";
    card.querySelector(".guide-popover-close-btn")?.setAttribute("aria-label", lang === "ru" ? "Завершить обучение" : "End tour");
    card.querySelector(".step-next")?.focus({ preventScroll: true });
    function cycle(e) {
      if (e.key !== "Tab") return;
      const buttons = card.querySelectorAll("button");
      if (!buttons.length) return;
      const first = buttons[0];
      const last = buttons[buttons.length - 1];
      if (document.activeElement === (e.shiftKey ? first : last)) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
      }
    }
    card.addEventListener("keydown", cycle);
    return () => card.removeEventListener("keydown", cycle);
  }, [lang, index]);
  return (
    <div className="tour-progress" aria-hidden ref={marker}>
      <div style={{ transform: `scaleX(${(index + 1) / total})` }} />
    </div>
  );
}

export default function PageTour({ page, title, lang, onStop, onComplete }) {
  const [tour, setTour] = useState(null);
  const onStopRef = useRef(onStop);
  onStopRef.current = onStop;
  useEffect(() => {
    // Also allow Escape while the next target is still being measured.
    const escape = (event) => {
      if (event.key === "Escape") onStopRef.current();
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, []);

  useEffect(() => {
    const root = document.getElementById("root");
    if (root) root.inert = true;
    const deadline = Date.now() + 3500;
    let timer;
    function prepare() {
      const waiting = page === "login"
        ? document.querySelector('form[aria-busy="true"]')
        : !document.querySelector('[data-page="' + page + '"]') || document.querySelector('[data-tour="loading"]');
      if (waiting && Date.now() < deadline) {
        timer = setTimeout(prepare, 100);
        return;
      }
      const built = makeTour(page, title, lang);
      if (!built.steps.length) {
        onStopRef.current();
        return;
      }
      setTour(built);
    }
    prepare();
    return () => {
      clearTimeout(timer);
      if (root) root.inert = false;
    };
  }, [page, title, lang]);

  if (!tour) return <button className="help-loading" onClick={onStop}>{lang === "ru" ? "Загрузка…" : "Loading…"}</button>;
  const lastStepId = tour.steps[tour.steps.length - 1]?.id;
  return (
    <Guide
      isActive tour={tour} steps={tour.steps} onStop={onStop}
      onNext={(stepId) => {
        if (stepId && stepId === lastStepId) onComplete?.();
      }}
      stageRadius={12} stagePadding={5} disableActiveInteraction animate={false}
      popoverClass="page-tour" progressText={lang === "ru" ? "{{current}} из {{total}}" : "{{current}} of {{total}}"}
      overlayClass="page-tour-overlay" onDeselected={moveSpotlight}
      renderFooter={(step) => step && (
        <StepProgress lang={lang} index={tour.steps.indexOf(step)} total={tour.steps.length} />
      )}
    />
  );
}
