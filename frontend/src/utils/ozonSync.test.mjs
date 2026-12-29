import test from "node:test";
import assert from "node:assert/strict";
import { moscowTime, ozonProgress } from "./ozonSync.mjs";

test("Ozon показывает только подтверждённое количество при неизвестном объёме", () => {
  assert.equal(ozonProgress({}), "");
  assert.equal(ozonProgress({completed_units: 0}), "Обработано · 0");
  assert.equal(ozonProgress({completed_units: 15, total_units: 28, unit_type: "batch"}), "Пакеты · 15 из 28");
});
test("Время UTC и время журнала в Москве совпадают", () => {
  const local = moscowTime("2026-12-25 11:05:00");
  assert.equal(moscowTime("2026-12-25T08:05:00Z"), local);
  assert.match(local, /11:05 МСК/);
  assert.equal(moscowTime(null), "—");
});
