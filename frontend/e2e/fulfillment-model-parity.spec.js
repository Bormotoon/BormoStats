import { expect, test } from "@playwright/test";

const OWNER_KEY = "bsk_0123456789abcdef_owner-secret";

const ownerPrincipal = {
  principal_id: "u-owner",
  organization_id: "default",
  role: "owner",
  scopes: ["read:analytics", "write:settings", "execute:marketplace"],
  auth_method: "user_key",
  name: "Owner",
  email: "owner@example.com",
  api_key_expires_at: null,
};

function json(route, status, body) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

test("End-to-end fulfillment_model filter across Stocks, Sales, Economics (+drilldown), and PnL", async ({ page }) => {
  const econOpsQueries = [];
  const salesQueries = [];
  const pnlDailyQueries = [];

  await page.route("**/health/**", (route) => json(route, 200, { status: "ok" }));
  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const fm = url.searchParams.get("fulfillment_model") || "";

    if (path.endsWith("/auth/setup")) return json(route, 200, { required: false });
    if (path.endsWith("/users/me")) return json(route, 200, ownerPrincipal);
    if (path.endsWith("/accounts")) {
      return json(route, 200, [
        { account_id: "wb-1", marketplace: "wb", organization_id: "default", title: "WB Main" },
        { account_id: "oz-1", marketplace: "ozon", organization_id: "default", title: "Ozon Main" },
      ]);
    }
    if (path.endsWith("/stocks/current")) {
      const all = [
        { day: "2026-12-15", marketplace: "wb", account_id: "wb-1", product_id: "90001", offer_id: "WB-1", title: "WB Item", warehouse_id: -999999, warehouse_name: "Склад WB", fulfillment_model: "FBW", stock_end: 20 },
        { day: "2026-12-15", marketplace: "wb", account_id: "wb-1", product_id: "90001", offer_id: "WB-1", title: "WB Item", warehouse_id: 1001, warehouse_name: "FBS Москва", fulfillment_model: "FBS", stock_end: 5 },
      ];
      const items = all.filter((i) => !fm || (fm === "fbo" && i.fulfillment_model === "FBW") || (fm === "fbs" && i.fulfillment_model === "FBS"));
      return json(route, 200, { items, pagination: { limit: 200, offset: 0, returned: items.length, has_more: false } });
    }
    if (path.endsWith("/sales/daily")) {
      salesQueries.push(fm);
      const all = [
        { day: "2026-12-15", marketplace: "wb", account_id: "wb-1", product_id: "90001", offer_id: "WB-1", title: "WB Item", fulfillment_model: "FBW", qty: 1, revenue: 1000, returns_qty: 0, payout: 850, has_unconfirmed_payout: 0 },
        { day: "2026-12-15", marketplace: "wb", account_id: "wb-1", product_id: "90001", offer_id: "WB-1", title: "WB Item", fulfillment_model: "FBS", qty: 1, revenue: 1200, returns_qty: 0, payout: 1050, has_unconfirmed_payout: 0 },
      ];
      const items = all.filter((i) => !fm || (fm === "fbo" && i.fulfillment_model === "FBW") || (fm === "fbs" && i.fulfillment_model === "FBS"));
      return json(route, 200, { items, pagination: { limit: 200, offset: 0, returned: items.length, has_more: false } });
    }
    if (path.endsWith("/economics")) {
      const fboItem = { sku: "90001", offer_id: "WB-1", title: "WB Item", marketplace: "wb", account_id: "wb-1", fulfillment_model: "FBW", fulfillment_models: ["FBW"], qty: 1, revenue: 1000, profit: 400, completeness_status: "complete", completeness_reasons: [] };
      const fbsItem = { sku: "90001", offer_id: "WB-1", title: "WB Item", marketplace: "wb", account_id: "wb-1", fulfillment_model: "FBS", fulfillment_models: ["FBS"], qty: 1, revenue: 1200, profit: 500, completeness_status: "complete", completeness_reasons: [] };
      const mixedItem = { sku: "90001", offer_id: "WB-1", title: "WB Item", marketplace: "wb", account_id: "wb-1", fulfillment_model: "MIXED", fulfillment_models: ["FBW", "FBS"], qty: 2, revenue: 2200, profit: 900, completeness_status: "complete", completeness_reasons: [] };
      const items = fm === "fbo" ? [fboItem] : fm === "fbs" ? [fbsItem] : fm === "dbs" ? [] : [mixedItem];
      return json(route, 200, {
        status: "ok",
        fulfillment_model: fm,
        excluded_unattributed_rub: fm ? -300 : 0,
        items,
        total: items[0] ? { ...items[0], sku: "total", offer_id: "Итого" } : null,
        notes: [],
        completeness_status: "complete",
        completeness_reasons: [],
      });
    }
    if (path.endsWith("/economics/operations")) {
      econOpsQueries.push(fm);
      return json(route, 200, {
        operations: [
          { marketplace: "wb", account_id: "wb-1", source: "raw_wb_sales_report", day: "2026-12-15", operation_id: "op-1", operation_type: "Продажа", sku: "90001", offer_id: "WB-1", qty_contribution: 1, amount: 1000, sign: "+", bucket: "F", currency: "RUB" },
        ],
      });
    }
    if (path.endsWith("/pnl")) {
      return json(route, 200, [
        { month: "2026-12", organization_id: "default", marketplace: "wb", account_id: "wb-1", revenue_rub: fm === "fbs" ? 1200 : 2200, commission_rub: 200, logistics_rub: 0, returns_cost_rub: 0, storage_rub: 0, other_costs_rub: 0, net_accrued_rub: 1000, cogs_rub: 200, gross_profit_rub: 800, ad_cost_rub: 0, additional_expenses_rub: 0, operating_profit_rub: 800, ebitda_rub: 800, net_profit_rub: 800, margin_pct: 66.7 },
      ]);
    }
    if (path.endsWith("/pnl/expenses")) return json(route, 200, []);
    if (path.endsWith("/pnl/daily")) {
      pnlDailyQueries.push(fm);
      return json(route, 200, {
        items: [{ day: "2026-12-15", revenue: fm === "fbs" ? 1200 : 2200, net_accrued: 1000, cogs: 200, ads: 0, buyer: 1200, tax: 0, external: 0, profit: 800 }],
        fulfillment_model: fm,
        excluded_unattributed_rub: fm ? -150 : 0,
        finance_status: "complete",
        ads_status: "loaded",
        reconciliation_bridge: { sales_gross_rub: 1200, returns_rub: 0, commission_and_fees_rub: 200, net_accrued_rub: 1000 },
      });
    }
    return json(route, 200, { items: [] });
  });

  await page.addInitScript((key) => {
    localStorage.setItem("bormostats_api_key", key);
    localStorage.setItem("bormostats_tour_done", "1");
  }, OWNER_KEY);

  // 1. Stocks
  await page.goto("/#/stocks");
  await page.getByRole("button", { name: "Склад продавца (FBS)" }).click();
  await expect(page).toHaveURL(/fulfillmentModel=fbs/);
  await expect(page.getByText("FBS Москва").first()).toBeVisible();

  // 2. Sales
  await page.goto("/#/sales");
  await expect(page.getByRole("columnheader", { name: "Артикул продавца" })).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Выручка" })).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Модель" })).toBeVisible();
  await page.getByRole("button", { name: "Склад продавца (FBS)" }).click();
  await expect(page).toHaveURL(/fulfillmentModel=fbs/);
  await expect.poll(() => salesQueries.includes("fbs")).toBe(true);
  await expect(page.locator("tbody").getByText("WB-1").first()).toBeVisible();
  await expect(page.locator("tbody").getByText(/1\s*200/).first()).toBeVisible();
  await expect(page.locator("tbody").getByText("FBS", { exact: true }).first()).toBeVisible();
  await expect(page.locator("tbody").getByText("FBW", { exact: true })).toHaveCount(0);
  await expect(page.locator("tbody").getByText(/1\s*000/)).toHaveCount(0);

  // 3. Economics + drilldown
  await page.goto("/#/economics");
  await page.getByRole("button", { name: "Склад продавца (FBS)" }).click();
  await expect(page).toHaveURL(/fulfillmentModel=fbs/);
  await expect(page.getByText(/без привязки к модели фулфилмента исключены/)).toBeVisible();
  await page.locator("tbody tr").nth(1).locator("td.cursor-pointer").nth(2).click();
  await expect.poll(() => econOpsQueries.includes("fbs")).toBe(true);

  // 4. PnL
  await page.goto("/#/pnl");
  await page.getByRole("button", { name: "Склад МП (FBO/FBW/FBY)" }).click();
  await expect(page).toHaveURL(/fulfillmentModel=fbo/);
  await expect(page.getByText(/учитываются только в режиме «Все модели»/)).toBeVisible();
  expect(pnlDailyQueries).toContain("fbo");
});
