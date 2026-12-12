import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { ALL_TOUR_PAGES, TOUR_PAGES as STEP_TOUR_PAGES, pageSteps } from "../guide/steps.js";
import {
  COMPLETED_KEY,
  TOUR_PAGES,
  getCompletedTours,
  markTourCompleted,
  resetCompletedTours,
} from "../guide/progress.js";

function extractAppPageKeys() {
  const source = readFileSync(new URL("../App.jsx", import.meta.url), "utf8");
  const match = source.match(/const PAGES = \{([\s\S]*?)\};/);
  assert.ok(match, "Could not locate PAGES map in App.jsx");
  return [...match[1].matchAll(/^\s*([a-zA-Z0-9_]+)\s*:/gm)].map((m) => m[1]);
}

function makeMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
  };
}

test("tour definitions cover login and every route in App.jsx", () => {
  const appPages = extractAppPageKeys().sort();
  assert.deepEqual([...STEP_TOUR_PAGES].sort(), appPages);
  assert.deepEqual([...TOUR_PAGES].sort(), appPages);
  assert.ok(ALL_TOUR_PAGES.includes("login"));
});

test("pageSteps returns valid bilingual steps and handles unknown pages safely", () => {
  assert.deepEqual(pageSteps("nonexistent-page"), []);
  assert.deepEqual(pageSteps(undefined), []);

  const unsafeHtml = /<\s*script|on[a-z]+\s*=|javascript:|<\s*iframe|<\s*img|<\s*svg/i;
  for (const page of ALL_TOUR_PAGES) {
    const steps = pageSteps(page);
    assert.ok(steps.length > 0, `Expected at least one tour step for ${page}`);
    for (const entry of steps) {
      assert.equal(entry.length, 5, `Step entry in ${page} must have 5 fields`);
      const [anchor, ruTitle, ruDesc, enTitle, enDesc] = entry;
      assert.equal(typeof anchor, "string");
      assert.ok(anchor.length > 0, `Empty anchor in ${page}`);
      for (const text of [ruTitle, ruDesc, enTitle, enDesc]) {
        assert.equal(typeof text, "string");
        assert.ok(text.trim().length > 0, `Empty copy for ${page}/${anchor}`);
        assert.ok(!unsafeHtml.test(text), `Unsafe HTML pattern in ${page}/${anchor}: ${text}`);
      }
    }
  }
});

test("tour completion progress persists, deduplicates, filters invalid entries, and resets", () => {
  const storage = makeMemoryStorage();
  assert.deepEqual(getCompletedTours(TOUR_PAGES, storage), []);

  assert.deepEqual(markTourCompleted("dashboard", TOUR_PAGES, storage), ["dashboard"]);
  assert.deepEqual(markTourCompleted("dashboard", TOUR_PAGES, storage), ["dashboard"]);
  assert.deepEqual(markTourCompleted("sales", TOUR_PAGES, storage), ["dashboard", "sales"]);
  assert.deepEqual(markTourCompleted("login", TOUR_PAGES, storage), ["dashboard", "sales"]);
  assert.deepEqual(getCompletedTours(TOUR_PAGES, storage), ["dashboard", "sales"]);

  storage.setItem(COMPLETED_KEY, JSON.stringify(["sales", "unknown", 42, "sales", "pricing"]));
  assert.deepEqual(getCompletedTours(TOUR_PAGES, storage), ["sales", "pricing"]);

  storage.setItem(COMPLETED_KEY, "{not-json");
  assert.deepEqual(getCompletedTours(TOUR_PAGES, storage), []);

  assert.deepEqual(resetCompletedTours(storage), []);
  assert.equal(storage.getItem(COMPLETED_KEY), null);
});

test("tour completion helpers tolerate disabled storage", () => {
  const brokenStorage = {
    getItem() { throw new Error("blocked"); },
    setItem() { throw new Error("blocked"); },
    removeItem() { throw new Error("blocked"); },
  };
  assert.deepEqual(getCompletedTours(TOUR_PAGES, brokenStorage), []);
  assert.deepEqual(markTourCompleted("dashboard", TOUR_PAGES, brokenStorage), ["dashboard"]);
  assert.deepEqual(resetCompletedTours(brokenStorage), []);
});
