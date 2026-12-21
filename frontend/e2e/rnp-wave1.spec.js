import { expect, test } from "@playwright/test";

const USER_KEY = "bsk_wave1_e2e_test_key";

const ACCOUNTS = [
  { account_id: "wb-1", marketplace: "wb", organization_id: "acme", title: "WB Demo" },
  { account_id: "oz-1", marketplace: "ozon", organization_id: "acme", title: "Ozon Demo" },
  { account_id: "ym-1", marketplace: "ym", organization_id: "acme", title: "YM Demo" },
];

function json(route, status, body) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

function xlsxFulfill(route, filename) {
  return route.fulfill({
    status: 200,
    contentType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    headers: { "Content-Disposition": `attachment; filename="${filename}"` },
    body: Buffer.from("PK\x03\x04mock-xlsx"),
  });
}

function makeMonitoring(mp) {
  const mk = mp === "all" ? "all" : mp;
  return {
    as_of_date: "2026-10-20",
    marketplace: mk,
    account_id: "",
    windows: {
      yesterday: {
        date_from: "2026-10-20",
        date_to: "2026-10-20",
        days_count: 1,
        orders_qty: 24,
        orders_rub: 36000,
        buyouts_qty: 18,
        revenue_rub: 27000,
        organic_revenue_rub: 24000,
        self_buyout_revenue_rub: 3000,
        internal_ad_rub: 2100,
        external_ad_rub: 600,
        total_ad_spend_rub: 2700,
        drr_orders_pct: 7.5,
        drr_buyouts_pct: 11.25,
        margin_after_tax_rub: 6400,
        margin_pct: 23.7,
        plan_orders_qty: 25,
        plan_orders_rub: 37500,
        plan_revenue_rub: 28000,
        plan_margin_rub: 6500,
        plan_ad_spend_rub: 2800,
      },
      week: {
        date_from: "2026-10-14",
        date_to: "2026-10-20",
        days_count: 7,
        orders_qty: 168,
        orders_rub: 252000,
        buyouts_qty: 126,
        revenue_rub: 189000,
        organic_revenue_rub: 174000,
        self_buyout_revenue_rub: 15000,
        internal_ad_rub: 14700,
        external_ad_rub: 3500,
        total_ad_spend_rub: 18200,
        drr_orders_pct: 7.22,
        drr_buyouts_pct: 10.46,
        margin_after_tax_rub: 44800,
        margin_pct: 23.7,
        plan_orders_qty: 175,
        plan_orders_rub: 262500,
        plan_revenue_rub: 196000,
        plan_margin_rub: 45500,
        plan_ad_spend_rub: 19600,
      },
      month: {
        date_from: "2026-10-01",
        date_to: "2026-10-20",
        days_count: 20,
        orders_qty: 480,
        orders_rub: 720000,
        buyouts_qty: 360,
        revenue_rub: 540000,
        organic_revenue_rub: 510000,
        self_buyout_revenue_rub: 30000,
        internal_ad_rub: 40000,
        external_ad_rub: 8000,
        total_ad_spend_rub: 48000,
        drr_orders_pct: 6.67,
        drr_buyouts_pct: 9.41,
        margin_after_tax_rub: 128000,
        margin_pct: 23.7,
        plan_orders_qty: 500,
        plan_orders_rub: 750000,
        plan_revenue_rub: 560000,
        plan_margin_rub: 130000,
        plan_ad_spend_rub: 56000,
      },
    },
    pacing: {
      month_plan: 800000,
      fact_mtd: 540000,
      days_in_month: 31,
      remaining_days: 12,
      elapsed_ratio: 19 / 31,
      plan_attainment: 540000 / 800000,
      pace_gap: 540000 / 800000 - 19 / 31,
      required_daily_pace: 21666.67,
      status: "ahead",
      by_metric: {
        revenue: {
          month_plan: 800000,
          fact_mtd: 540000,
          days_in_month: 31,
          remaining_days: 12,
          elapsed_ratio: 19 / 31,
          plan_attainment: 0.675,
          pace_gap: 0.062,
          required_daily_pace: 21666.67,
          status: "ahead",
        },
        orders_rub: {
          month_plan: 1050000,
          fact_mtd: 720000,
          days_in_month: 31,
          remaining_days: 12,
          elapsed_ratio: 19 / 31,
          plan_attainment: 0.6857,
          pace_gap: 0.0728,
          required_daily_pace: 27500,
          status: "ahead",
        },
        margin: {
          month_plan: 200000,
          fact_mtd: 128000,
          days_in_month: 31,
          remaining_days: 12,
          elapsed_ratio: 19 / 31,
          plan_attainment: 0.64,
          pace_gap: 0.0271,
          required_daily_pace: 6000,
          status: "ahead",
        },
      },
    },
    inventory: { stock_qty: 420, stock_cost_rub: 210000, turnover_days: 23.3 },
    by_sku: [
      {
        marketplace: mk === "all" ? "ozon" : mk,
        account_id: mk === "wb" ? "wb-1" : mk === "ym" ? "ym-1" : "oz-1",
        product_id: "SKU-101",
        offer_id: "ART-101",
        title: "Термокружка стальная",
        image_url: "",
        yesterday: { revenue_rub: 27000, orders_rub: 36000 },
        week: { revenue_rub: 189000, orders_rub: 252000 },
        month: { revenue_rub: 540000, orders_rub: 720000 },
        pacing: { status: "ahead" },
        stock_qty: 420,
        stock_cost_rub: 210000,
        turnover_days: 23.3,
        plan_revenue_rub: 800000,
        plan_margin_rub: 200000,
        plan_orders_qty: 534,
        plan_orders_rub: 1066667,
        competitor_ref_url: "https://example.com/comp",
        competitor_monthly_qty: 600,
        competitor_avg_check_rub: 1450,
      },
    ],
    is_estimated: false,
    data_status_reason: null,
    finance_status: "complete",
    source_coverage: {},
    tax_status: "estimated",
  };
}

function makePulse(mp, groupBy) {
  const mk = mp === "all" ? "ozon" : mp;
  const favVal = mk === "wb" ? 18 : null;
  const cell = {
    orders_qty: 12,
    orders_rub: 18000,
    plan_orders_qty_day: 15,
    plan_orders_rub_day: 22500,
    avg_check_rub: 1500,
    cancellations_qty: 1,
    returns_qty: 1,
    buyouts_qty: 10,
    revenue_rub: 15000,
    buyer_revenue_rub: 14200,
    organic_revenue_rub: 13500,
    self_buyout_revenue_rub: 1500,
    internal_ad_rub: 1100,
    external_ad_rub: 400,
    total_ad_spend_rub: 1500,
    drr_orders_pct: 8.33,
    drr_buyouts_pct: 11.11,
    ad_impressions: mk === "wb" ? null : 4200,
    ad_clicks: mk === "wb" ? null : 210,
    ad_carts: mk === "ym" ? 14 : null,
    ad_orders: mk === "wb" ? null : 6,
    funnel_impressions: 5000,
    funnel_views: 310,
    funnel_favorites: favVal,
    funnel_clicks: 310,
    funnel_carts: 45,
    funnel_orders: 12,
    margin_after_tax_rub: 3800,
    stock_qty: 420,
    turnover_days: 23.3,
    notes: [],
  };
  return {
    date_from: "2026-10-19",
    date_to: "2026-10-20",
    marketplace: mp || "all",
    account_id: "",
    group_by: groupBy || "sku",
    days: ["2026-10-19", "2026-10-20"],
    rows: [
      {
        marketplace: mk,
        account_id: mk === "wb" ? "wb-1" : mk === "ym" ? "ym-1" : "oz-1",
        product_id: groupBy === "account" ? "" : "SKU-101",
        offer_id: groupBy === "account" ? "" : "ART-101",
        title: groupBy === "account" ? "Кабинет" : "Термокружка стальная",
        image_url: "",
        cells: { "2026-10-19": cell, "2026-10-20": cell },
        summary: cell,
      },
    ],
    totals_by_day: { "2026-10-19": cell, "2026-10-20": cell },
    summary: cell,
    notes_by_day: {
      "2026-10-19": [],
      "2026-10-20": [
        {
          note_id: "n-1",
          note_date: "2026-10-20",
          note_type: "price_change",
          title: "Снизили цену на 5%",
          status: "active",
          ab_hold_enabled: true,
          marketplace: mk,
          account_id: "",
          product_id: "SKU-101",
          offer_id: "ART-101",
        },
      ],
    },
    is_estimated: false,
    data_status_reason: null,
    finance_status: "complete",
    source_coverage: {},
    tax_status: "estimated",
  };
}

function makeAbcRows(marginEatersOnly) {
  const rows = [
    {
      day: "2026-10-20",
      marketplace: "ozon",
      account_id: "oz-1",
      product_id: "10001",
      offer_id: "ART-STAR",
      title: "Флагманский товар",
      image_url: "",
      revenue_60d: 450000,
      share_pct: 0.72,
      cumulative_share_pct: 0.72,
      abc_class: "A",
      abc_revenue_class: "A",
      margin_60d: 140000,
      margin_share_pct: 0.92,
      margin_cum_share_pct: 0.92,
      abc_margin_class: "A",
      abc_combined: "AA",
      is_loss: false,
      is_margin_eater: false,
      xyz_class: "X",
      daily_mean_qty: 12.5,
      daily_stddev_qty: 1.0,
      cv_pct: 8.0,
      stock_qty: 200,
      stock_cost_rub: 100000,
      cogs_60d: 150000,
      net_profit_60d: 120000,
      roi_pct: 80.0,
      gmroi: 1.4,
      gmroi_annualized: 8.52,
      turnover_days: 16.0,
      is_estimated: false,
      data_status_reason: null,
      cost_status: "confirmed",
    },
    {
      day: "2026-10-20",
      marketplace: "ym",
      account_id: "ym-1",
      product_id: "20002",
      offer_id: "ART-EATER",
      title: "Убыточный локомотив",
      image_url: "",
      revenue_60d: 175000,
      share_pct: 0.28,
      cumulative_share_pct: 1.0,
      abc_class: "A",
      abc_revenue_class: "A",
      margin_60d: -12500,
      margin_share_pct: 0.0,
      margin_cum_share_pct: 1.0,
      abc_margin_class: "D",
      abc_combined: "AD",
      is_loss: true,
      is_margin_eater: true,
      xyz_class: "Y",
      daily_mean_qty: 5.0,
      daily_stddev_qty: 0.9,
      cv_pct: 18.0,
      stock_qty: 90,
      stock_cost_rub: 72000,
      cogs_60d: 90000,
      net_profit_60d: -15000,
      roi_pct: -16.67,
      gmroi: -0.17,
      gmroi_annualized: -1.05,
      turnover_days: 18.0,
      is_estimated: false,
      data_status_reason: null,
      cost_status: "confirmed",
    },
  ];
  return marginEatersOnly ? rows.filter((r) => r.is_margin_eater) : rows;
}

function makeFunnelCompare(mp) {
  const isWbOrAll = mp === "wb" || mp === "all";
  return {
    marketplace: mp || "all",
    account_id: "",
    period_a: { from: "2026-10-01", to: "2026-10-10" },
    period_b: { from: "2026-10-11", to: "2026-10-20" },
    steps: [
      { step: "impressions", label: "Показы", unit: "count", value_a: 10000, value_b: 12500, delta_abs: 2500, delta_pct: 25.0, is_applicable: true },
      { step: "views", label: "Просмотры карточки", unit: "count", value_a: 800, value_b: 1000, delta_abs: 200, delta_pct: 25.0, is_applicable: true },
      { step: "favorites", label: "В избранное", unit: "count", value_a: isWbOrAll ? 90 : null, value_b: isWbOrAll ? 120 : null, delta_abs: isWbOrAll ? 30 : null, delta_pct: isWbOrAll ? 33.33 : null, is_applicable: isWbOrAll },
      { step: "carts", label: "В корзину", unit: "count", value_a: 160, value_b: 240, delta_abs: 80, delta_pct: 50.0, is_applicable: true },
      { step: "orders", label: "Заказы, шт", unit: "count", value_a: 40, value_b: 60, delta_abs: 20, delta_pct: 50.0, is_applicable: true },
      { step: "orders_rub", label: "Заказы, ₽", unit: "rub", value_a: 60000, value_b: 90000, delta_abs: 30000, delta_pct: 50.0, is_applicable: true },
      { step: "cr_cart_to_order", label: "CR корзина → заказ", unit: "percent", value_a: 25.0, value_b: 25.0, delta_abs: 0.0, delta_pct: 0.0, is_applicable: true },
    ],
    notes: [
      {
        note_id: "n-1",
        note_date: "2026-10-12",
        note_type: "content_change",
        title: "Обновили инфографику обложки",
        status: "confirmed",
        marketplace: mp || "all",
        account_id: "",
        product_id: "SKU-101",
      },
    ],
    is_estimated: mp === "all",
    data_status_reason: mp === "all" ? "Показатель «В избранное» доступен только на WB" : null,
    finance_status: "complete",
    source_coverage: {},
    tax_status: "disabled",
  };
}

async function setupMockApi(page, { role = "manager", onWrite = null, onPlanPut = null } = {}) {
  const plansStore = [
    {
      plan_id: "plan-1",
      organization_id: "acme",
      marketplace: "ozon",
      account_id: "oz-1",
      plan_month: "2026-10-01",
      product_id: "SKU-101",
      offer_id: "ART-101",
      group_sku: "",
      plan_margin_rub: 200000,
      plan_avg_check_rub: 1500,
      plan_buyout_pct: 75,
      plan_margin_pct: 25,
      plan_drr_pct: 10,
      plan_orders_qty: 712,
      plan_orders_rub: 1066666.67,
      plan_revenue_rub: 800000,
      plan_ad_spend_rub: 80000,
      competitor_ref_url: "https://example.com/comp",
      competitor_monthly_qty: 600,
      competitor_avg_check_rub: 1450,
    },
  ];

  const notesStore = [
    {
      note_id: "n-1",
      organization_id: "acme",
      marketplace: "ozon",
      account_id: "oz-1",
      product_id: "SKU-101",
      offer_id: "ART-101",
      note_date: "2026-10-20",
      note_type: "price_change",
      title: "Снизили цену на 5%",
      hypothesis_text: "Ожидаем рост CR в заказ",
      result_text: "",
      status: "active",
      ab_hold_enabled: true,
      ab_start_date: "2026-10-20",
      ab_end_date: "2026-10-27",
      created_by: "u-1",
    },
  ];

  const adjustmentsStore = [
    {
      adjustment_id: "adj-1",
      organization_id: "acme",
      marketplace: "wb",
      account_id: "wb-1",
      product_id: "SKU-101",
      offer_id: "ART-101",
      size: "",
      event_date: "2026-10-19",
      kind: "external_ad",
      channel: "Telegram",
      qty: 0,
      unit_buyout_rub: 0,
      extra_cost_rub: 0,
      total_amount_rub: 2500,
      comment: "Посев в канале",
      created_by: "u-1",
    },
  ];

  await page.route("**/health/**", (route) => json(route, 200, { status: "ok" }));
  await page.route("**/api/v1/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const method = req.method();

    if (method !== "GET" && onWrite) {
      onWrite({ method, path });
    }

    if (path.endsWith("/users/me")) {
      return json(route, 200, {
        principal_id: "u-1",
        organization_id: "acme",
        organization_name: "Demo Shop",
        role,
        scopes: role === "viewer" ? ["read:analytics"] : ["read:analytics", "write:settings"],
        auth_method: "user_key",
        name: role === "viewer" ? "Ann Viewer" : "Max Manager",
        email: "demo@example.com",
      });
    }
    if (path.endsWith("/accounts")) return json(route, 200, ACCOUNTS);
    if (path.endsWith("/freshness")) return json(route, 200, { marts: [] });
    if (path.endsWith("/bridge/status")) return json(route, 200, { connected: false });

    // RNP endpoints
    if (path.endsWith("/rnp/monitoring")) {
      return json(route, 200, makeMonitoring(url.searchParams.get("marketplace") || "all"));
    }
    if (path.endsWith("/rnp/pulse")) {
      return json(
        route,
        200,
        makePulse(url.searchParams.get("marketplace") || "all", url.searchParams.get("group_by") || "sku"),
      );
    }
    if (path.endsWith("/rnp/export.xlsx")) {
      return xlsxFulfill(route, "rnp_2026-10-01_2026-10-20.xlsx");
    }
    if (path.endsWith("/rnp/plans")) {
      if (method === "GET") return json(route, 200, plansStore);
      const body = req.postDataJSON();
      onPlanPut?.(body);
      const items = Array.isArray(body) ? body : (body.plans || [body]);
      const saved = items.map((it, idx) => {
        const record = {
          ...it,
          plan_id: it.plan_id || `plan-new-${plansStore.length + idx + 1}`,
          organization_id: "acme",
          plan_orders_qty: it.plan_orders_qty || 100,
          plan_orders_rub: 150000,
          plan_revenue_rub: 120000,
          plan_ad_spend_rub: 12000,
        };
        const existingIdx = plansStore.findIndex((p) => p.plan_id === record.plan_id);
        if (existingIdx >= 0) plansStore[existingIdx] = record;
        else plansStore.push(record);
        return record;
      });
      return json(route, 200, saved);
    }
    if (path.endsWith("/rnp/plans/copy-previous")) {
      return json(route, 200, { copied: 1, skipped: 0 });
    }
    if (path.endsWith("/rnp/plans/autofill")) {
      return json(route, 200, { created: 1, skipped: 0 });
    }

    // Notes endpoints
    if (path.endsWith("/notes/timeline")) {
      return json(route, 200, notesStore);
    }
    if (path.endsWith("/notes")) {
      if (method === "GET") return json(route, 200, notesStore);
      const body = req.postDataJSON();
      const item = { ...body, note_id: `n-${notesStore.length + 1}`, organization_id: "acme", created_by: "u-1" };
      notesStore.unshift(item);
      return json(route, 201, item);
    }

    // Adjustments endpoints
    if (path.endsWith("/adjustments")) {
      if (method === "GET") return json(route, 200, adjustmentsStore);
      const body = req.postDataJSON();
      const item = {
        ...body,
        adjustment_id: `adj-${adjustmentsStore.length + 1}`,
        organization_id: "acme",
        total_amount_rub: body.total_amount_rub ?? 1000,
        created_by: "u-1",
      };
      adjustmentsStore.unshift(item);
      return json(route, 201, item);
    }

    // Double ABC-XYZ endpoints
    if (path.endsWith("/abc-xyz/export.xlsx")) {
      return xlsxFulfill(route, "abc_xyz_all.xlsx");
    }
    if (path.endsWith("/abc-xyz")) {
      const eatersOnly = url.searchParams.get("margin_eaters_only") === "true";
      return json(route, 200, makeAbcRows(eatersOnly));
    }

    // Funnel Compare & Funnel endpoints
    if (path.endsWith("/funnel/compare")) {
      return json(route, 200, makeFunnelCompare(url.searchParams.get("marketplace") || "all"));
    }
    if (path.includes("/funnel/")) {
      if (path.endsWith("/finance")) return json(route, 200, { daily: [], stocks: [], advertising: [], notes: [] });
      return json(route, 200, { items: [], pagination: { limit: 1000, offset: 0, returned: 0, next_offset: null, has_more: false } });
    }

    // Ads overview
    if (path.endsWith("/ads/overview")) {
      return json(route, 200, {
        level: "cabinet",
        summary: { payable_cash_cost_rub: 12000, ordered_amount: 120000, ctr_pct: 4.5, cpc_rub: 18, cpm_rub: 150, drr_orders_pct: 10, roas: 10 },
        campaigns: [],
        offers: { applicable: true, items: [] },
        services: { shows: { rows: [] }, sales: { rows: [] }, reviews: { rows: [] } },
        reconciliation: { unmatched_rows: [] },
      });
    }

    return json(route, 200, { items: [], pagination: { limit: 1000, offset: 0, returned: 0, next_offset: null, has_more: false } });
  });
}

async function signIn(page) {
  await page.goto("#/rnp");
  await page.evaluate((key) => sessionStorage.setItem("bormostats_api_key", key), USER_KEY);
  await page.reload();
}

test("Wave 1 RNP, Double ABC/GMROI, Funnel Compare & Ads render cleanly across wb/ozon/ym/all without console errors", async ({ page }) => {
  const pageErrors = [];
  const consoleErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });

  const planPutBodies = [];
  await setupMockApi(page, {
    role: "manager",
    onPlanPut: (body) => planPutBodies.push(body),
  });
  await signIn(page);

  // 1. RNP Monitoring & Pacing
  await expect(page.locator("main")).toContainText("Темп выполнения плана (Pacing)");
  await expect(page.locator("main")).toContainText("С опережением");
  await expect(page.locator("main")).toContainText("Термокружка стальная");

  // 2. RNP XLSX export download trigger
  const [rnpDownload] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Экспорт XLSX" }).click(),
  ]);
  expect(rnpDownload.suggestedFilename()).toContain("rnp_");

  // 3. RNP Plan Editor (copy-previous, autofill, inline driver recalculation & marketplace reset)
  await page.getByRole("tab", { name: "План" }).click();
  await expect(page.locator("main")).toContainText("ART-101");

  await page.getByRole("button", { name: "Копировать из прошлого месяца" }).click();
  await expect(page.locator("main")).toContainText("Скопировано планов из предыдущего месяца: 1");

  await page.getByRole("button", { name: "Автозаполнение по факту 30д" }).click();
  await expect(page.locator("main")).toContainText("Автозаполнено черновиков по факту 30д: 1");

  // Editing plan_margin_rub recalculates plan_orders_qty instead of keeping stale override
  await page.getByLabel("План маржи SKU-101").fill("400000");
  await expect(page.locator("main")).toContainText("1 423 шт");
  await page.getByRole("button", { name: "Сохранить план SKU-101" }).click();
  expect(planPutBodies.at(-1)?.plan_orders_qty).toBe(1423);

  await page.getByRole("button", { name: "Добавить план" }).click();
  await expect(page.getByRole("button", { name: "Сохранить план", exact: true })).toBeVisible();
  const createForm = page.locator("form").filter({ hasText: "Новый план продаж" });
  await createForm.getByLabel("Площадка").selectOption("ozon");
  await expect(createForm.getByLabel("Кабинет")).toHaveValue("oz-1");
  await createForm.getByLabel("Площадка").selectOption("wb");
  await expect(createForm.getByLabel("Кабинет")).toHaveValue("wb-1");
  await createForm.getByLabel("Площадка").selectOption("all");
  await expect(createForm.getByLabel("Кабинет")).toHaveValue("");

  // 4. RNP Daily Matrix (Ozon & All & Account grouping)
  await page.getByRole("tab", { name: "РНП по дням" }).click();
  await expect(page.locator("main")).toContainText("Заказы факт, шт");
  await expect(page.locator("main")).toContainText("В избранное");
  // Zero WB-only terminology leakage in Ozon/all view
  await expect(page.locator("main")).not.toContainText("СПП WB");
  await expect(page.locator("main")).not.toContainText("склад WB");
  await expect(page.locator("main")).not.toContainText("nmID");
  await page.getByRole("button", { name: "По кабинетам" }).click();
  await expect(page.locator("main")).toContainText("Ozon · Кабинет");

  // 5. External Ads & Self-buyouts tab + create entry
  await page.getByRole("tab", { name: "Внеш. реклама и самовыкупы" }).click();
  await expect(page.locator("main")).toContainText("Посев в канале");
  await page.getByLabel("Артикул площадки", { exact: true }).fill("SKU-202");
  await page.getByLabel("Сумма расхода, ₽", { exact: true }).fill("3500");
  await page.getByRole("button", { name: "Добавить запись" }).click();
  await expect(page.locator("main")).toContainText("SKU-202");

  // 6. Notes drawer open + create note
  await page.getByRole("button", { name: /Гипотезы и заметки/ }).click();
  const drawer = page.getByRole("dialog", { name: "Журнал гипотез и заметок" });
  await expect(drawer).toBeVisible();
  await expect(drawer).toContainText("Снизили цену на 5%");
  await drawer.getByLabel("Заголовок").fill("Тестовая гипотеза E2E");
  await drawer.getByRole("button", { name: "Добавить заметку" }).click();
  await expect(drawer).toContainText("Тестовая гипотеза E2E");
  await drawer.getByRole("button", { name: "Закрыть журнал" }).click();

  // 7. Double ABC-XYZ + Margin Eaters filter + Export XLSX
  await page.goto("#/abcXyz");
  await expect(page.locator("main")).toContainText("AA");
  await expect(page.locator("main")).toContainText("Убыток (D)");
  await expect(page.locator("main")).toContainText("Пожиратель маржи");
  await expect(page.locator("main")).toContainText("80,0%");
  await page.getByRole("button", { name: /Пожиратели маржи/ }).click();
  await expect(page.locator("main")).not.toContainText("Флагманский товар");
  await expect(page.locator("main")).toContainText("Убыточный локомотив");
  const [abcDownload] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Экспорт XLSX" }).click(),
  ]);
  expect(abcDownload.suggestedFilename()).toContain("abc_xyz_");

  // 8. Funnel Compare across all, wb, ozon, ym
  await page.goto("#/funnel");
  await page.locator('[data-tour="tabs"]').getByRole("button", { name: /Сравнение «До \/ После»/ }).click();
  await expect(page.locator("main")).toContainText("Обновили инфографику обложки");
  await expect(page.locator("main")).toContainText("+25,0%");

  for (const [label, expectInapplicable] of [
    ["Wildberries", false],
    ["Ozon", true],
    ["Яндекс Маркет", true],
    ["Все площадки", false],
  ]) {
    await page.getByRole("button", { name: label, exact: true }).click();
    await expect(page.locator("main")).toContainText("Показы");
    if (expectInapplicable) {
      await expect(page.locator("main")).toContainText("Не применимо");
      await expect(page.locator("main")).not.toContainText("СПП WB");
      await expect(page.locator("main")).not.toContainText("склад WB");
    }
  }

  // 9. Ads page timeline markers
  await page.goto("#/ads");
  await expect(page.locator("main")).toContainText("Маркеры заметок и изменений за период");
  await expect(page.locator("main")).toContainText("Снизили цену на 5%");

  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});

test("RBAC viewer role is read-only on RNP plans, adjustments, and notes", async ({ page }) => {
  const writes = [];
  const pageErrors = [];
  const consoleErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });

  await setupMockApi(page, {
    role: "viewer",
    onWrite: (w) => writes.push(w),
  });
  await signIn(page);

  await expect(page.locator("main")).toContainText("Режим чтения (viewer)");

  // Plan tab: read-only, no create/copy/autofill buttons
  await page.getByRole("tab", { name: "План" }).click();
  await expect(page.locator("main")).toContainText("Только просмотр");
  await expect(page.getByRole("button", { name: "Добавить план" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Копировать из прошлого месяца" })).toHaveCount(0);

  // Adjustments tab: read-only, no add/import buttons
  await page.getByRole("tab", { name: "Внеш. реклама и самовыкупы" }).click();
  await expect(page.locator("main")).toContainText("Только просмотр");
  await expect(page.getByRole("button", { name: "Добавить запись" })).toHaveCount(0);

  // Notes drawer: read-only, no add/delete buttons
  await page.getByRole("button", { name: /Гипотезы и заметки/ }).click();
  const drawer = page.getByRole("dialog", { name: "Журнал гипотез и заметок" });
  await expect(drawer).toContainText("Только просмотр");
  await expect(drawer.getByRole("button", { name: "Добавить заметку" })).toHaveCount(0);

  expect(writes).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
