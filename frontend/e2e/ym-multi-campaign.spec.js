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

test("multi-campaign YM UI: AccountSwitcher, Settings, Pricing, and Economics drilldown", async ({ page }) => {
  let savedValues = null;
  let drilldownQuery = null;
  const pricingBreakdownQueries = [];

  await page.route("**/health/**", (route) => json(route, 200, { status: "ok" }));
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;

    if (path.endsWith("/auth/setup")) return json(route, 200, { required: false });
    if (path.endsWith("/users/me")) return json(route, 200, ownerPrincipal);
    if (path.endsWith("/accounts")) {
      return json(route, 200, [
        { account_id: "11111", marketplace: "ym", organization_id: "default", title: "Яндекс Маркет FBY (11111)" },
        { account_id: "22222", marketplace: "ym", organization_id: "default", title: "Яндекс Маркет FBS (22222)" },
      ]);
    }
    if (path.endsWith("/marketplace-credentials") && request.method() === "GET") {
      return json(route, 200, [
        {
          marketplace: "ym",
          account_id: "11111",
          account_ids: ["11111", "22222"],
          campaign_ids: ["11111", "22222"],
          campaigns: [
            { campaign_id: "11111", account_id: "11111", placement_type: "FBY", title: "Яндекс Маркет FBY (11111)" },
            { campaign_id: "22222", account_id: "22222", placement_type: "FBS", title: "Яндекс Маркет FBS (22222)" },
          ],
          manageable: true,
          source: "managed",
          revision: "10",
          configured: { YM_API_KEY: true, YM_BUSINESS_ID: true, YM_CAMPAIGN_ID: true, YM_API_KEY_PRICING: false, YM_API_KEY_REVIEWS: false },
        },
      ]);
    }
    if (path.endsWith("/marketplace-credentials/ym") && request.method() === "PUT") {
      savedValues = request.postDataJSON();
      return json(route, 200, {
        marketplace: "ym",
        account_id: "11111",
        account_ids: ["11111", "22222", "33333"],
        campaign_ids: ["11111", "22222", "33333"],
        campaigns: [],
        manageable: true,
        source: "managed",
        revision: "11",
        configured: { YM_API_KEY: true, YM_BUSINESS_ID: true, YM_CAMPAIGN_ID: true, YM_API_KEY_PRICING: false, YM_API_KEY_REVIEWS: false },
      });
    }
    if (path.endsWith("/pricing/breakdown")) {
      const aid = url.searchParams.get("account_id") || "";
      pricingBreakdownQueries.push(aid);
      const all = [
        { marketplace: "wb", account_id: "wb1", offer_id: "SKU-WB", product_id: "WB-1", title: "WB Item", list_price: 900, seller_discount_pct: 0, seller_price: 900, commission_pct: 10, commission_rub: 90, acquiring_rub: 9, logistics_rub: 40, fees_rub: 139 },
        { marketplace: "ym", account_id: "11111", offer_id: "SKU-1", product_id: "SKU-1", title: "Item", list_price: 1000, seller_discount_pct: 0, seller_price: 1000, commission_pct: 10, commission_rub: 100, acquiring_rub: 10, logistics_rub: 50, fees_rub: 160 },
        { marketplace: "ym", account_id: "22222", offer_id: "SKU-1", product_id: "SKU-1", title: "Item", list_price: 1200, seller_discount_pct: 0, seller_price: 1200, commission_pct: 10, commission_rub: 120, acquiring_rub: 12, logistics_rub: 80, fees_rub: 212 },
      ];
      return json(route, 200, aid ? all.filter((r) => r.account_id === aid) : all);
    }
    if (path.endsWith("/pricing/compare")) return json(route, 200, []);
    if (path.endsWith("/pricing/status")) return json(route, 200, { marketplace_actions_enabled: true });
    if (path.endsWith("/economics/operations")) {
      drilldownQuery = Object.fromEntries(url.searchParams.entries());
      return json(route, 200, { operations: [] });
    }
    if (path.endsWith("/economics")) {
      return json(route, 200, {
        items: [
          { marketplace: "ym", account_id: "11111", sku: "SKU-1", offer_id: "SKU-1", qty: 1, revenue: 1000, profit: 300 },
          { marketplace: "ym", account_id: "22222", sku: "SKU-1", offer_id: "SKU-1", qty: 1, revenue: 1200, profit: 350 },
        ],
        total: { sku: "total", qty: 2, revenue: 2200, profit: 650 },
        finance_status: "complete",
      });
    }
    if (path.includes("/insights/")) return json(route, 200, []);
    return json(route, 200, { items: [], pagination: { limit: 1000, offset: 0, returned: 0, next_offset: null, has_more: false } });
  });

  await page.goto("#/dashboard");
  await page.evaluate((key) => sessionStorage.setItem("bormostats_api_key", key), OWNER_KEY);
  await page.reload();

  // 1. AccountSwitcher grouping & selection label
  await page.locator('[data-tour="account"] button').first().click();
  await expect(page.getByText("Яндекс Маркет — все (2)")).toBeVisible();
  await expect(page.getByText("Яндекс Маркет FBY (11111)")).toBeVisible();
  await expect(page.getByText("Яндекс Маркет FBS (22222)")).toBeVisible();
  await page.getByText("Яндекс Маркет FBS (22222)").click();
  await expect(page.locator('[data-tour="account"] button').first()).toContainText("Яндекс Маркет FBS (22222)");

  // 2. Settings -> MarketplaceConnections: YM_BUSINESS_ID locked, YM_CAMPAIGN_ID editable
  await page.goto("#/settings");
  await page.getByRole("button", { name: "Яндекс Маркет — все (2)", exact: true }).click();
  const bizInput = page.getByLabel("Business ID");
  await expect(bizInput).toBeDisabled();
  const campInput = page.getByLabel("Campaign ID");
  await expect(campInput).toBeEnabled();
  await expect(campInput).toHaveValue("11111, 22222");
  await campInput.fill("11111, 22222, 33333");
  await page.getByRole("button", { name: "Сохранить ключи" }).click();
  await expect.poll(() => savedValues?.values?.YM_CAMPAIGN_ID).toBe("11111, 22222, 33333");

  // 3. Economics: badges and drilldown passes account_id
  await page.goto("#/economics");
  await expect(page.getByText("11111").first()).toBeVisible();
  await expect(page.getByText("22222").first()).toBeVisible();
  await page.locator("tbody tr", { hasText: "22222" }).locator("td").nth(1).click();
  await expect.poll(() => drilldownQuery?.account_id).toBe("22222");

  // 4. Pricing: aggregated YM shows both 11111 and 22222 badges; accountId filters; switching to WB drops YM account_id
  await page.goto("#/pricing?marketplace=ym");
  await expect(page.getByText("11111").first()).toBeVisible();
  await expect(page.getByText("22222").first()).toBeVisible();

  await page.goto("#/pricing?marketplace=ym&accountId=22222");
  await expect.poll(() => pricingBreakdownQueries[pricingBreakdownQueries.length - 1]).toBe("22222");
  await expect(page.getByText("11111")).toHaveCount(0);

  await page.getByRole("button", { name: /Сменить площадку/i }).click();
  await page.getByRole("button", { name: /Wildberries/i }).click();
  await expect.poll(() => pricingBreakdownQueries[pricingBreakdownQueries.length - 1]).toBe("");
  await expect(page).not.toHaveURL(/accountId=22222/);
});
