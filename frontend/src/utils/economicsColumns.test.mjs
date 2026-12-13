import test from "node:test";
import assert from "node:assert/strict";
import { ECONOMICS_GROUPS, ALL_ECONOMICS_COLUMNS } from "./economicsColumns.js";
import { roundHalfAwayFromZero } from "./formats.js";
import { buildXlsx } from "./xlsx.js";

test("costs group includes all 5 marketplace expense triplets without duplicating marketing", () => {
  const costs = ECONOMICS_GROUPS.find((g) => g.id === "costs");
  assert.ok(costs, "costs group should exist");
  const keys = new Set(costs.columns.map((c) => c.key));
  for (const field of ["logistics", "reverse_logistics", "acquiring", "storage", "cross_docking"]) {
    assert.ok(keys.has(field), `missing ${field}`);
    assert.ok(keys.has(`${field}_unit`), `missing ${field}_unit`);
    assert.ok(keys.has(`${field}_pct`), `missing ${field}_pct`);
  }
  assert.equal(keys.has("marketing"), false);
});

test("buyer_revenue column and group are labeled Оплата покупателя", () => {
  const buyerGroup = ECONOMICS_GROUPS.find((g) => g.id === "buyer");
  assert.equal(buyerGroup?.label, "Оплата покупателя");
  const col = ALL_ECONOMICS_COLUMNS.find((c) => c.key === "buyer_revenue");
  assert.equal(col?.label, "Оплата покупателя");
});

test("bonuses group includes bonus_accrued_rub and bonus_netted_rub", () => {
  const bonuses = ECONOMICS_GROUPS.find((g) => g.id === "bonuses");
  assert.ok(bonuses, "bonuses group should exist");
  const accrued = ALL_ECONOMICS_COLUMNS.find((c) => c.key === "bonus_accrued_rub");
  const netted = ALL_ECONOMICS_COLUMNS.find((c) => c.key === "bonus_netted_rub");
  assert.equal(accrued?.label, "Начислено баллов");
  assert.equal(netted?.label, "Зачтено баллов в услугах");
});

test("CA (index 78) and CB (index 79) coordinates remain profit_unit and profit, with v2 breakdown at CF+", () => {
  assert.equal(ALL_ECONOMICS_COLUMNS[78]?.key, "profit_unit");
  assert.equal(ALL_ECONOMICS_COLUMNS[79]?.key, "profit");
  assert.equal(ALL_ECONOMICS_COLUMNS[82]?.key, "abc");
  assert.equal(ALL_ECONOMICS_COLUMNS[83]?.key, "direct_accruals_f");
});

test("roundHalfAwayFromZero rounds negative and positive halves away from zero", () => {
  assert.equal(roundHalfAwayFromZero(-1392.485, 2), -1392.49);
  assert.equal(roundHalfAwayFromZero(797.585, 2), 797.59);
  assert.equal(roundHalfAwayFromZero(null, 2), null);
});

test("buildXlsx produces CA=profit_unit, CB=profit, and empty XML cells for null", async () => {
  const headers = ALL_ECONOMICS_COLUMNS.map((c) => ({
    label: c.groupLabel ? `${c.groupLabel} · ${c.label}` : c.label,
    type: c.type === "image" ? "text" : c.type,
  }));
  const rowNull = ALL_ECONOMICS_COLUMNS.map((c) => (c.key === "offer_id" ? "AS957" : null));
  const blob = buildXlsx("Экономика", headers, [rowNull]);
  const text = new TextDecoder().decode(await blob.arrayBuffer());
  assert.ok(text.includes('<c r="CA1"'), "CA1 header must exist");
  assert.ok(text.includes("Чистая Прибыль · На единицу"), "CA1 label must match");
  assert.ok(text.includes('<c r="CB1"'), "CB1 header must exist");
  assert.ok(text.includes("Чистая Прибыль · Сумма"), "CB1 label must match");
  assert.ok(text.includes('<c r="CF1"'), "CF1 header must exist");
  assert.equal(text.includes('<c r="CA2"'), false, "null profit_unit must emit empty cell, not 0 or —");
  assert.equal(text.includes('<c r="CB2"'), false, "null profit must emit empty cell, not 0 or —");
});
