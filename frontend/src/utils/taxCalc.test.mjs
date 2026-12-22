import assert from "node:assert/strict";
import test from "node:test";
import { calculateUsnIncomeTax, USN_OVER_300K_CAP_2026 } from "./taxCalc.js";

test("USN Income IP without employees deducts 1% contribution in full (5.3M -> 318k)", () => {
  const res = calculateUsnIncomeTax({
    income: 5300000,
    rate: 0.06,
    fixedContributions: 0,
    hasEmployees: false,
  });
  assert.equal(res.usnCalculated, 318000);
  assert.equal(res.over300k, 50000);
  assert.equal(res.deductedContributions, 50000);
  assert.equal(res.usnPayable, 268000);
  assert.equal(res.totalPayable, 318000);
});

test("USN Income IP with employees caps deduction at 50% of calculated tax", () => {
  const res = calculateUsnIncomeTax({
    income: 1000000,
    rate: 0.06,
    fixedContributions: 50000,
    hasEmployees: true,
  });
  // usn = 60,000, max deduction = 30,000, contrib = 50,000 + 7,000 = 57,000
  assert.equal(res.usnCalculated, 60000);
  assert.equal(res.over300k, 7000);
  assert.equal(res.deductedContributions, 30000);
  assert.equal(res.usnPayable, 30000);
  assert.equal(res.totalPayable, 87000);
});

test("USN 1% contribution is capped per Art. 430 NK RF", () => {
  const res = calculateUsnIncomeTax({
    income: 100000000,
    rate: 0.06,
    hasEmployees: false,
  });
  assert.equal(res.over300k, USN_OVER_300K_CAP_2026);
});
