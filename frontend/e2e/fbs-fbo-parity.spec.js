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

test("Stocks & Integrations FBO/FBW + FBS/rFBS parity UI", async ({ page }) => {
  const stockQueries = [];

  await page.route("**/health/**", (route) => json(route, 200, { status: "ok" }));
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;

    if (path.endsWith("/auth/setup")) return json(route, 200, { required: false });
    if (path.endsWith("/users/me")) return json(route, 200, ownerPrincipal);
    if (path.endsWith("/accounts")) {
      return json(route, 200, [
        { account_id: "wb-1", marketplace: "wb", organization_id: "default", title: "WB Main" },
        { account_id: "oz-1", marketplace: "ozon", organization_id: "default", title: "Ozon Main" },
      ]);
    }
    if (path.endsWith("/stocks/current")) {
      const fm = url.searchParams.get("fulfillment_model") || "";
      stockQueries.push(fm);
      const allItems = [
        {
          day: "2026-12-15",
          marketplace: "wb",
          account_id: "wb-1",
          product_id: "90001",
          offer_id: "WB-ART-1",
          title: "WB Item",
          warehouse_id: -999999,
          warehouse_name: "Склад WB",
          fulfillment_model: "FBW",
          stock_end: 20,
          avg_daily_sales_14d: 1,
          days_until_stockout: 20,
          reorder_qty: 0,
        },
        {
          day: "2026-12-15",
          marketplace: "wb",
          account_id: "wb-1",
          product_id: "90001",
          offer_id: "WB-ART-1",
          title: "WB Item",
          warehouse_id: 1001,
          warehouse_name: "Склад FBS Москва",
          fulfillment_model: "FBS",
          stock_end: 5,
          avg_daily_sales_14d: 1,
          days_until_stockout: 5,
          reorder_qty: 0,
        },
        {
          day: "2026-12-15",
          marketplace: "ozon",
          account_id: "oz-1",
          product_id: "80001",
          offer_id: "OZ-ART-1",
          title: "Ozon Item",
          warehouse_id: 202,
          warehouse_name: "Ozon rFBS Склад",
          fulfillment_model: "RFBS",
          stock_end: 9,
          avg_daily_sales_14d: 0.5,
          days_until_stockout: 18,
          reorder_qty: 0,
        },
      ];
      const filtered = allItems.filter((item) => {
        if (fm === "fbo") return ["FBO", "FBW", "FBY"].includes(item.fulfillment_model);
        if (fm === "fbs") return item.fulfillment_model === "FBS";
        if (fm === "dbs") return ["DBS", "RFBS"].includes(item.fulfillment_model);
        return true;
      });
      return json(route, 200, {
        items: filtered,
        pagination: { limit: 200, offset: 0, returned: filtered.length, has_more: false },
      });
    }
    if (path.endsWith("/integrations/stock/config")) {
      return json(route, 200, {
        ym_stock_mode: "partner",
        ym_campaign_id: "",
        ym_account_id: "default",
        ym_accounts: [],
        wb_warehouses: [
          { account_id: "wb-1", warehouse_id: 1001, name: "Склад FBS Москва", delivery_type: 1, fulfillment_model: "FBS", stock_push_supported: true },
        ],
        ozon_warehouses: [
          { account_id: "oz-1", warehouse_id: 202, name: "Ozon rFBS Склад", is_rfbs: true, fulfillment_model: "RFBS", status: "created", stock_push_supported: true },
        ],
      });
    }
    if (path.endsWith("/integrations/subscriptions")) return json(route, 200, []);
    if (path.endsWith("/integrations/logs")) return json(route, 200, []);
    if (path.endsWith("/integrations/events")) return json(route, 200, []);
    if (path.endsWith("/sync/status")) return json(route, 200, { datasets: [], recent_runs: [] });
    return json(route, 200, {});
  });

  await page.goto("#/dashboard");
  await page.evaluate((key) => {
    sessionStorage.setItem("bormostats_api_key", key);
    sessionStorage.setItem("bormostats_organization_id", "default");
  }, OWNER_KEY);
  await page.reload();

  // 1. Stocks page: verify warehouses & model filter
  await page.goto("#/stocks");
  await expect(page.getByText("Склад FBS Москва").first()).toBeVisible();
  await expect(page.getByText("Ozon rFBS Склад").first()).toBeVisible();
  await expect(page.getByText("FBW", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("rFBS", { exact: true }).first()).toBeVisible();

  await page.getByRole("button", { name: "Склад продавца (FBS)" }).click();
  await expect.poll(() => stockQueries.includes("fbs")).toBeTruthy();

  await page.getByRole("button", { name: "Склад МП (FBO/FBW/FBY)" }).click();
  await expect.poll(() => stockQueries.includes("fbo")).toBeTruthy();

  // 2. Integrations page: WB & Ozon seller warehouses list
  await page.goto("#/integrations?marketplace=wb&accountId=wb-1&tab=stock");
  await expect(page.getByText("Доступные склады продавца (WB):")).toBeVisible();
  await page.getByRole("button", { name: /1001.*Склад FBS Москва/ }).click();
  await expect(page.getByPlaceholder("ID склада WB")).toHaveValue("1001");

  await page.goto("#/integrations?marketplace=ozon&accountId=oz-1&tab=stock");
  await expect(page.getByText("Доступные склады продавца (Ozon):")).toBeVisible();
  await page.getByRole("button", { name: /202.*Ozon rFBS Склад/ }).click();
  await expect(page.getByPlaceholder("ID склада Ozon")).toHaveValue("202");

  // 3. Webhooks tab: seller warehouses block must NOT be rendered in webhook form
  await page.getByRole("button", { name: "Webhook подписки" }).click();
  await page.getByRole("button", { name: "Добавить" }).click();
  await expect(page.getByPlaceholder("https://...")).toBeVisible();
  await expect(page.getByText(/Доступные склады продавца/)).toHaveCount(0);
});
