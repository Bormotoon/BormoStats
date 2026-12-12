import test from "node:test";
import assert from "node:assert/strict";
import { ECONOMICS_GROUPS, ALL_ECONOMICS_COLUMNS } from "./economicsColumns.js";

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
