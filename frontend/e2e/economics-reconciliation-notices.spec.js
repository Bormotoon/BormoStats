import { expect, test } from "@playwright/test";

const owner = {
  principal_id: "u-owner", organization_id: "default", role: "owner",
  scopes: ["read:analytics", "write:settings"], auth_method: "user_key",
  name: "Owner", email: "owner@example.com", api_key_expires_at: null,
};
const day = "2026-12-10";
const cases = [
  { title: "complete CPO, zero net balance with daily differences", cpo: 100, status: "mismatch", compared: 2, delta: 0, green: true },
  { title: "unallocated CPO and nonzero balance", cpo: 75, status: "mismatch", compared: 2, delta: 25, green: false },
  { title: "zero net balance but incomplete coverage", cpo: 100, status: "partial", compared: 1, delta: 0, green: false },
];

for (const scenario of cases) {
  test(scenario.title, async ({ page }) => {
    const row = { marketplace: "ozon", account_id: "default", sku: "123", offer_id: "TEST-SKU", qty: 1, revenue: 1000, profit: 100 };
    const fixture = {
      status: "ok", items: [row], total: { ...row, sku: "total", offer_id: "Итого" },
      finance_status: "complete", completeness_status: "complete", marketplaces: ["ozon"],
      cis_coverage_complete: false, cis_missing_days: [day], notes: [],
      ozon_cpo_reconciliation: { default: {
        status: scenario.cpo === 100 ? "matched" : "partial",
        linked_rub: scenario.cpo, finance_rub: 100,
        matched_days: [day], zero_days: [], missing_days: [],
      } },
      ozon_balance_reconciliation: { default: {
        status: scenario.status, compared_days: scenario.compared, requested_days: 2,
        accrual_compared_rub: 1000, balance_compared_rub: 1000 + scenario.delta,
        signed_delta_rub: scenario.delta, absolute_delta_rub: 50,
        differing_days: [{ day, accrual_rub: 500, balance_rub: 525, delta_rub: 25 }],
        missing_accrual_days: scenario.compared === 1 ? ["2026-12-11"] : [],
        missing_balance_days: [], source_errors: false,
      } },
    };
    const respond = (route, body) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    await page.route("**/health/**", route => respond(route, { status: "ok" }));
    await page.route("**/api/v1/**", route => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith("/auth/setup")) return respond(route, { required: false });
      if (path.endsWith("/users/me")) return respond(route, owner);
      if (path.endsWith("/accounts")) return respond(route, [{ account_id: "default", marketplace: "ozon", organization_id: "default", title: "Ozon" }]);
      if (path.endsWith("/economics")) return respond(route, fixture);
      return respond(route, { items: [] });
    });
    await page.addInitScript(() => {
      localStorage.setItem("bormostats_api_key", "bsk_0123456789abcdef_owner-secret");
      localStorage.setItem("bormostats_tour_done", "1");
    });
    await page.goto("/#/economics");
    await expect(page.getByText("TEST-SKU", { exact: true }).first()).toBeVisible();
    const cpo = page.getByText("Оплата за заказ Ozon (default):", { exact: true });
    if (scenario.cpo === 100) await expect(cpo).toHaveCount(0);
    else await expect(cpo).toBeVisible();
    const balance = page.locator("details").filter({ has: page.locator("summary").filter({ hasText: /Баланс (сверён|Ozon)/ }) });
    await expect(balance).toHaveCount(1);
    await expect(balance).toHaveClass(scenario.green ? /bg-green-50/ : /bg-amber-50/);
    const summary = balance.locator("summary");
    if (scenario.green) await expect(summary).toContainText("Баланс сверён");
    else await expect(summary).not.toContainText("Баланс сверён");
    const detail = balance.getByText("Сумма абсолютных расхождений по датам:", { exact: false });
    await expect(detail).toBeHidden();
    await summary.click();
    await expect(detail).toBeVisible();
    await expect(balance.getByRole("cell", { name: day, exact: true })).toBeVisible();
    await summary.click();
    await expect(detail).toBeHidden();
    const warning = page.getByText(/Не загружены отчёты СНГ за/);
    await expect(warning).toBeVisible();
    expect(await warning.evaluate(el => el.previousElementSibling?.querySelector("summary")?.textContent === "Источники и правила расчёта")).toBe(true);
  });
}
