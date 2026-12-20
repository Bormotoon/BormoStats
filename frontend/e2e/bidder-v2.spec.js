import { expect, test } from "@playwright/test";

const ADMIN_KEY = "bsk_bidder_v2_admin_key";
const VIEWER_KEY = "bsk_bidder_v2_viewer_key";

const ACCOUNTS = [
  { account_id: "wb-1", marketplace: "wb", organization_id: "acme", title: "WB Main" },
  { account_id: "oz-1", marketplace: "ozon", organization_id: "acme", title: "Ozon Main" },
  { account_id: "ym-1", marketplace: "ym", organization_id: "acme", title: "YM Main" },
];

const INITIAL_CAMPAIGNS = [
  {
    campaign_id: "wb-camp-1",
    marketplace: "wb",
    account_id: "wb-1",
    title: "Поиск + Полка WB",
    status: "active",
    daily_budget: 5000,
    current_cpm: 240,
    current_cpc: null,
  },
  {
    campaign_id: "oz-camp-1",
    marketplace: "ozon",
    account_id: "oz-1",
    title: "Трафареты Ozon",
    status: "running",
    daily_budget: 3000,
    current_cpm: 180,
    current_cpc: 14,
  },
  {
    campaign_id: "ym-camp-1",
    marketplace: "ym",
    account_id: "ym-1",
    title: "Буст продаж Маркет",
    status: "active",
    daily_budget: 2500,
    current_cpm: 6.5,
    current_cpc: null,
  },
];

const INITIAL_RULES = [
  {
    rule_id: "rule-wb-1",
    campaign_id: "wb-camp-1",
    marketplace: "wb",
    account_id: "wb-1",
    strategy: "target_drr",
    bid_mode: "cpm",
    target_cpm: 240,
    max_cpm: 450,
    min_bid: 120,
    max_bid: 450,
    standby_bid: 125,
    step_bid: 10,
    max_step_pct: 20,
    target_drr_pct: 12,
    max_drr_pct: 18,
    target_cpo_rub: 0,
    max_cpo_rub: 0,
    target_position: 5,
    target_pos_min: 1,
    target_pos_max: 8,
    competitor_product_id: "",
    organic_top_guard_pos: 3,
    min_stock_days_guard: 7,
    use_rnp_plan_pacing: true,
    product_id: "12345678",
    placement: "combined",
    schedule: { "0_00": { mode: "standby", multiplier: 1.0 } },
    ab_hold_note_id: "note-ab-1",
    ab_hold_active: true,
    auto_minus_config: {
      enabled: true,
      min_views: 500,
      min_clicks: 15,
      max_spend_no_orders_rub: 300,
      max_cpo_multiplier: 2.0,
      min_ctr_pct: 0.3,
      whitelist_phrases: ["термокружка"],
      above_target_cooldown_minutes: 60,
      max_gap_enable_per_tick: 1,
      auto_shelf_exhausted_pause: false,
      pause_on_empty_keywords: false,
    },
    auto_paused: true,
    auto_pause_reason: "Пустой список ключевых фраз",
    auto_paused_at: "2026-10-20T09:00:00Z",
    is_active: true,
    dry_run: true,
  },
  {
    rule_id: "rule-oz-1",
    campaign_id: "oz-camp-1",
    marketplace: "ozon",
    account_id: "oz-1",
    strategy: "target_cpo",
    bid_mode: "cpc",
    target_cpm: 14,
    max_cpm: 35,
    min_bid: 5,
    max_bid: 35,
    standby_bid: 6,
    step_bid: 2,
    max_step_pct: 20,
    target_drr_pct: 0,
    max_drr_pct: 0,
    target_cpo_rub: 180,
    max_cpo_rub: 250,
    target_position: 0,
    target_pos_min: 0,
    target_pos_max: 0,
    competitor_product_id: "",
    organic_top_guard_pos: 0,
    min_stock_days_guard: 5,
    use_rnp_plan_pacing: false,
    product_id: "987654",
    placement: "combined",
    schedule: {},
    ab_hold_note_id: "",
    auto_minus_config: { enabled: false },
    auto_paused: false,
    auto_pause_reason: "",
    is_active: true,
    dry_run: true,
  },
  {
    rule_id: "rule-ym-1",
    campaign_id: "ym-camp-1",
    marketplace: "ym",
    account_id: "ym-1",
    strategy: "target_drr",
    bid_mode: "boost_pct",
    target_cpm: 6.5,
    max_cpm: 15.0,
    min_bid: 1.5,
    max_bid: 15.0,
    standby_bid: 0.5,
    step_bid: 0.5,
    max_step_pct: 20,
    target_drr_pct: 8.0,
    max_drr_pct: 12.0,
    target_cpo_rub: 0,
    max_cpo_rub: 0,
    target_position: 0,
    target_pos_min: 0,
    target_pos_max: 0,
    competitor_product_id: "",
    organic_top_guard_pos: 0,
    min_stock_days_guard: 7,
    use_rnp_plan_pacing: true,
    product_id: "SKU-YM-101",
    placement: "combined",
    schedule: {},
    ab_hold_note_id: "",
    auto_minus_config: { enabled: false },
    auto_paused: false,
    auto_pause_reason: "",
    is_active: true,
    dry_run: true,
  },
];

const INITIAL_CLUSTERS = [
  {
    marketplace: "wb",
    account_id: "wb-1",
    campaign_id: "wb-camp-1",
    product_id: "12345678",
    cluster_id: "cl-1",
    norm_query: "термокружка стальная",
    impressions: 12000,
    clicks: 420,
    adds_to_cart: 52,
    orders: 14,
    cost_rub: 2100,
    revenue_rub: 21000,
    ctr_pct: 3.5,
    cr_pct: 3.33,
    cpo_rub: 150,
    drr_pct: 10.0,
    avg_pos: 4.2,
    current_bid: 240,
    status: "active",
    maturity_tier: "FULL",
  },
  {
    marketplace: "wb",
    account_id: "wb-1",
    campaign_id: "wb-camp-1",
    product_id: "12345678",
    cluster_id: "cl-2",
    norm_query: "подарок дешево",
    impressions: 1800,
    clicks: 22,
    adds_to_cart: 1,
    orders: 0,
    cost_rub: 480,
    revenue_rub: 0,
    ctr_pct: 1.22,
    cr_pct: 0,
    cpo_rub: null,
    drr_pct: null,
    avg_pos: 18.5,
    current_bid: 240,
    status: "active",
    maturity_tier: "PFO",
  },
  {
    marketplace: "wb",
    account_id: "wb-1",
    campaign_id: "wb-camp-1",
    product_id: "12345678",
    cluster_id: "cl-3",
    norm_query: "кружка походная",
    impressions: 120,
    clicks: 3,
    adds_to_cart: 0,
    orders: 0,
    cost_rub: 32,
    revenue_rub: 0,
    ctr_pct: 2.5,
    cr_pct: 0,
    cpo_rub: null,
    drr_pct: null,
    avg_pos: 28.0,
    current_bid: 240,
    status: "active",
    maturity_tier: "GAP",
  },
];

const INITIAL_DECISIONS = [
  {
    decision_id: "dec-1",
    run_id: "run-1",
    organization_id: "acme",
    marketplace: "wb",
    account_id: "wb-1",
    campaign_id: "wb-camp-1",
    product_id: "12345678",
    cluster_id: "",
    rule_id: "rule-wb-1",
    strategy: "target_drr",
    action_type: "set_bid",
    before_bid: 240,
    after_bid: 255,
    resolve_cpo_rub: 185,
    estimated_ctr: 0.035,
    estimated_cr: 0.04,
    window_days_used: 14,
    maturity_tier: "FULL",
    reason_code: "target_drr_rnp_pace",
    reason_human: "Ставка скорректирована с учётом целевого ДРР 12% и темпа РНП",
    metrics_snapshot: { avg_order_check_rub: 1500, rnp_pace_gap: -0.04 },
    dry_run: 1,
    status: "simulated",
    created_at: "2026-10-20T10:15:00Z",
  },
  {
    decision_id: "dec-2",
    run_id: "run-1",
    organization_id: "acme",
    marketplace: "ozon",
    account_id: "oz-1",
    campaign_id: "oz-camp-1",
    product_id: "987654",
    cluster_id: "",
    rule_id: "rule-oz-1",
    strategy: "target_cpo",
    action_type: "standby",
    before_bid: 14,
    after_bid: 6,
    resolve_cpo_rub: 180,
    estimated_ctr: 0.028,
    estimated_cr: 0.055,
    window_days_used: 7,
    maturity_tier: "FULL",
    reason_code: "out_of_stock_standby",
    reason_human: "Оборачиваемость ниже порога (4.2 < 5 дн.): перевод в дежурную ставку",
    metrics_snapshot: { turnover_days: 4.2, min_stock_days_guard: 5 },
    dry_run: 1,
    status: "simulated",
    created_at: "2026-10-20T10:16:00Z",
  },
  {
    decision_id: "dec-3",
    run_id: "run-1",
    organization_id: "acme",
    marketplace: "ym",
    account_id: "ym-1",
    campaign_id: "ym-camp-1",
    product_id: "SKU-YM-101",
    cluster_id: "",
    rule_id: "rule-ym-1",
    strategy: "target_drr",
    action_type: "set_bid",
    before_bid: 6.5,
    after_bid: 7.5,
    resolve_cpo_rub: 160,
    estimated_ctr: null,
    estimated_cr: null,
    window_days_used: 14,
    maturity_tier: "FULL",
    reason_code: "target_drr_boost",
    reason_human: "Буст продаж увеличен до 7.5% в рамках целевого ДРР 8%",
    metrics_snapshot: { target_drr_pct: 8.0, unit_margin_pct: 22.0 },
    dry_run: 1,
    status: "simulated",
    created_at: "2026-10-20T10:17:00Z",
  },
];

function json(route, status, body) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

async function setupBidderMock(page, { role = "admin", onWrite = null, onPatchRule = null, onClusterExclude = null } = {}) {
  const rulesStore = structuredClone(INITIAL_RULES);
  const clustersStore = structuredClone(INITIAL_CLUSTERS);
  const decisionsStore = structuredClone(INITIAL_DECISIONS);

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
        scopes: role === "viewer" ? ["read:analytics"] : ["read:analytics", "write:settings", "execute:marketplace"],
        auth_method: "user_key",
        name: role === "viewer" ? "Ann Viewer" : "Alex Admin",
        email: "demo@example.com",
      });
    }
    if (path.endsWith("/accounts")) return json(route, 200, ACCOUNTS);
    if (path.endsWith("/freshness")) return json(route, 200, { marts: [] });
    if (path.endsWith("/bridge/status")) return json(route, 200, { connected: false });

    if (path.endsWith("/notes")) {
      return json(route, 200, [
        {
          note_id: "note-ab-1",
          marketplace: "wb",
          account_id: "wb-1",
          product_id: "12345678",
          note_date: "2026-10-20",
          note_type: "content_change",
          title: "Тест новой обложки",
          status: "active",
          ab_hold_enabled: true,
        },
      ]);
    }

    if (path.endsWith("/bidder/campaigns")) {
      const mp = url.searchParams.get("marketplace") || "";
      const aid = url.searchParams.get("account_id") || "";
      const filtered = INITIAL_CAMPAIGNS.filter(
        (c) => (!mp || c.marketplace === mp) && (!aid || c.account_id === aid),
      );
      return json(route, 200, filtered);
    }

    if (path.endsWith("/bidder/rules")) {
      const mp = url.searchParams.get("marketplace") || "";
      const aid = url.searchParams.get("account_id") || "";
      if (method === "GET") {
        const filtered = rulesStore.filter(
          (r) => (!mp || r.marketplace === mp) && (!aid || r.account_id === aid),
        );
        return json(route, 200, filtered);
      }
      const body = req.postDataJSON();
      const created = {
        ...body,
        rule_id: `rule-new-${rulesStore.length + 1}`,
        is_active: true,
        dry_run: body.dry_run ?? true,
        auto_paused: false,
      };
      rulesStore.push(created);
      return json(route, 201, created);
    }

    if (path.includes("/bidder/rules/") && path.endsWith("/reset-auto-pause")) {
      const ruleId = path.split("/").slice(-2)[0];
      const idx = rulesStore.findIndex((r) => r.rule_id === ruleId);
      if (idx < 0) return json(route, 404, { detail: "rule not found" });
      rulesStore[idx] = {
        ...rulesStore[idx],
        auto_paused: false,
        auto_pause_reason: "",
        auto_paused_at: null,
      };
      return json(route, 200, rulesStore[idx]);
    }

    if (path.includes("/bidder/rules/") && path.endsWith("/simulate")) {
      const ruleId = path.split("/").slice(-2)[0];
      const rule = rulesStore.find((r) => r.rule_id === ruleId);
      if (!rule) return json(route, 404, { detail: "rule not found" });
      return json(route, 200, {
        action_type: "set_bid",
        before_bid: rule.target_cpm,
        after_bid: rule.marketplace === "ym" ? 7.0 : rule.target_cpm + 15,
        resolve_cpo_rub: 190,
        estimated_ctr: 0.032,
        estimated_cr: 0.045,
        window_days_used: 14,
        maturity_tier: "FULL",
        reason_code: "sim_ok",
        reason_human: "Симуляция расчёта ставки выполнена в безопасном режиме",
        ab_hold_applied: Boolean(rule.ab_hold_active),
        metrics_snapshot: { turnover_days: 22 },
      });
    }

    if (path.includes("/bidder/rules/")) {
      const ruleId = path.split("/").pop();
      const idx = rulesStore.findIndex((r) => r.rule_id === ruleId);
      if (idx < 0) return json(route, 404, { detail: "rule not found" });
      if (method === "DELETE") {
        rulesStore.splice(idx, 1);
        return json(route, 200, { deleted: true });
      }
      if (method === "PATCH") {
        const patch = req.postDataJSON();
        onPatchRule?.({ ruleId, patch });
        rulesStore[idx] = { ...rulesStore[idx], ...patch };
        return json(route, 200, rulesStore[idx]);
      }
    }

    if (path.endsWith("/bidder/clusters")) {
      const mp = url.searchParams.get("marketplace") || "all";
      if (mp === "ym" || mp === "ozon") {
        return json(route, 200, {
          applicable: false,
          reason: "Поисковые кластеры не применимы для данной площадки",
          items: [],
        });
      }
      return json(route, 200, {
        applicable: true,
        reason: null,
        items: clustersStore,
      });
    }

    if (path.includes("/bidder/clusters/") && path.endsWith("/exclude")) {
      const clusterId = path.split("/").slice(-2)[0];
      const body = req.postDataJSON();
      onClusterExclude?.({ clusterId, body });
      if (body.marketplace === "ym" || body.marketplace === "ozon") {
        return json(route, 200, {
          status: "unsupported",
          cluster_id: clusterId,
          reason: "Исключение поисковых кластеров не поддерживается для данной площадки",
        });
      }
      const row = clustersStore.find((c) => c.cluster_id === clusterId);
      if (row) {
        row.status = body.action === "exclude" ? "excluded" : "active";
      }
      return json(route, 200, { status: body.immediate ? "applied" : "queued", cluster_id: clusterId });
    }

    if (path.endsWith("/bidder/decisions")) {
      const mp = url.searchParams.get("marketplace") || "all";
      const act = url.searchParams.get("action_type") || "";
      const filtered = decisionsStore.filter(
        (d) => (mp === "all" || d.marketplace === mp) && (!act || d.action_type === act),
      );
      return json(route, 200, filtered);
    }

    if (path.endsWith("/bidder/actions")) {
      return json(route, 200, [
        {
          action_id: "act-1",
          marketplace: "wb",
          target_id: "wb-camp-1",
          before_value: 230,
          after_value: 240,
          status: "simulated",
          response_status: null,
          response_body: "",
          created_at: "2026-10-20T09:30:00Z",
        },
      ]);
    }

    return json(route, 200, { items: [], pagination: { limit: 1000, offset: 0, returned: 0, next_offset: null, has_more: false } });
  });
}

async function signIn(page, key = ADMIN_KEY) {
  await page.goto("#/bidder");
  await page.evaluate((k) => sessionStorage.setItem("bormostats_api_key", k), key);
  await page.reload();
}

test("Bidder v2 works across wb/ozon/ym/all, Simple<->Pro, 7x24 schedule, clusters, A/B Hold, reset auto-pause, simulate & decisions with zero console errors", async ({ page }) => {
  const pageErrors = [];
  const consoleErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });

  const patchCalls = [];
  const clusterCalls = [];
  await setupBidderMock(page, {
    role: "admin",
    onPatchRule: (call) => patchCalls.push(call),
    onClusterExclude: (call) => clusterCalls.push(call),
  });
  await signIn(page, ADMIN_KEY);

  // 1. All-marketplaces view: all 3 campaigns render cleanly with zero WB terminology leakage or Ozon read-only stub
  const main = page.locator("main");
  await expect(main).toContainText("Поиск + Полка WB");
  await expect(main).toContainText("Трафареты Ozon");
  await expect(main).toContainText("Буст продаж Маркет");
  await expect(main).not.toContainText("режиме чтения");
  await expect(main).not.toContainText("СПП WB");
  await expect(main).not.toContainText("nm_id WB");

  // Preserve essential data-tour anchors in Simple mode
  await expect(page.locator('[data-tour="campaign"]').first()).toBeVisible();
  await expect(page.locator('[data-tour="bid"]').first()).toBeVisible();
  await expect(page.locator('[data-tour="max"]').first()).toBeVisible();
  await expect(page.locator('[data-tour="position"]').first()).toBeVisible();
  await expect(page.locator('[data-tour="article"]').first()).toBeVisible();
  await expect(page.locator('[data-tour="dry"]').first()).toBeVisible();
  await expect(page.locator('[data-tour="delete"]').first()).toBeVisible();
  await expect(page.locator('[data-tour="log"]')).toBeVisible();

  // 2. A/B Hold badge & Auto-pause reset
  const wbCard = page.getByTestId("campaign-card-wb-camp-1");
  await expect(wbCard.getByTestId("ab-hold-badge")).toContainText("A/B Hold активен");
  await expect(wbCard.getByTestId("auto-pause-banner-rule-wb-1")).toContainText("Пустой список ключевых фраз");
  await wbCard.getByRole("button", { name: "Сбросить авто-паузу" }).click();
  await expect(wbCard.getByTestId("auto-pause-banner-rule-wb-1")).toHaveCount(0);

  // 3. Simulate step
  await wbCard.getByRole("button", { name: "Симулировать шаг" }).click();
  await expect(wbCard.getByTestId("sim-result-rule-wb-1")).toContainText("Симуляция расчёта ставки выполнена");
  await expect(wbCard.getByTestId("sim-result-rule-wb-1")).toContainText("190,00");

  // 4. Switch Simple -> Pro mode
  await page.getByRole("button", { name: "Профи", exact: true }).click();
  await expect(wbCard.getByTestId("strategy-selector")).toBeVisible();
  await expect(wbCard.getByTestId("schedule-grid-7x24")).toBeVisible();

  // 5. 7x24 Schedule interaction + save
  const wbSchedule = wbCard.getByTestId("schedule-grid-7x24");
  await wbSchedule.getByRole("button", { name: "Пауза", exact: true }).click();
  await wbSchedule.locator('[data-slot="0_01"]').click();
  await expect(wbSchedule.locator('[data-slot="0_01"]')).toHaveAttribute("data-mode", "paused");
  await wbCard.getByRole("button", { name: "Сохранить стратегию" }).click();
  expect(patchCalls.some((c) => c.ruleId === "rule-wb-1" && c.patch.schedule?.["0_01"]?.mode === "paused")).toBe(true);

  // 6. Ozon selectable bid_mode (cpc -> cpm)
  const ozCard = page.getByTestId("campaign-card-oz-camp-1");
  await ozCard.getByLabel("Режим ставки").selectOption("cpm");
  await ozCard.getByRole("button", { name: "Сохранить стратегию" }).click();
  expect(patchCalls.some((c) => c.ruleId === "rule-oz-1" && c.patch.bid_mode === "cpm")).toBe(true);

  // 7. YM parity: positional strategies & placement hidden/disabled with clear explanation
  const ymCard = page.getByTestId("campaign-card-ym-camp-1");
  await expect(ymCard).toContainText("Позиционные стратегии и размещение не применимы для Яндекс Маркета");
  const ymStratOptions = await ymCard.getByLabel("Стратегия").locator("option").allTextContents();
  expect(ymStratOptions.join(" ")).not.toContain("Целевая позиция");
  expect(ymStratOptions.join(" ")).not.toContain("Обгон конкурента");

  // 8. Search Clusters tab: FULL/PFO/GAP + Exclude / Restore / Whitelist
  await page.getByRole("tab", { name: "Поисковые кластеры" }).click();
  const clusterTable = page.getByTestId("cluster-table");
  await expect(clusterTable).toContainText("термокружка стальная");
  await expect(clusterTable).toContainText("FULL");
  await expect(clusterTable).toContainText("PFO");
  await expect(clusterTable).toContainText("GAP");

  const pfoRow = clusterTable.locator("tr", { hasText: "подарок дешево" });
  await pfoRow.getByRole("button", { name: "Исключить" }).click();
  expect(clusterCalls.at(-1)?.body).toMatchObject({
    marketplace: "wb",
    action: "exclude",
    immediate: false,
  });
  await expect(pfoRow).toContainText("Исключён");
  await pfoRow.getByRole("button", { name: "Восстановить" }).click();
  await expect(pfoRow).toContainText("Активен");
  await clusterTable.locator("tr", { hasText: "термокружка стальная" }).getByRole("button", { name: "В белый список" }).click();
  expect(clusterCalls.at(-1)?.body.action).toBe("whitelist");

  // Switch to WB-filtered mode explicitly (CPM rule + FULL/PFO/GAP clusters)
  await page.goto("#/bidder?marketplace=wb&accountId=wb-1");
  await page.getByRole("tab", { name: "Правила и кампании" }).click();
  await expect(page.getByTestId("campaign-card-wb-camp-1")).toBeVisible();
  await expect(page.getByTestId("campaign-card-wb-camp-1")).toContainText("240,00 ₽");
  await expect(page.getByTestId("campaign-card-oz-camp-1")).toHaveCount(0);
  await expect(page.getByTestId("campaign-card-ym-camp-1")).toHaveCount(0);
  await page.getByRole("tab", { name: "Поисковые кластеры" }).click();
  const wbClusterTable = page.getByTestId("cluster-table");
  await expect(wbClusterTable).toContainText("термокружка стальная");
  await expect(wbClusterTable).toContainText("FULL");
  await expect(wbClusterTable).toContainText("PFO");
  await expect(wbClusterTable).toContainText("GAP");

  // Switch to YM and Ozon to verify ClusterTable handles applicable=false cleanly with "Не применимо"
  await page.goto("#/bidder?marketplace=ym&accountId=ym-1");
  await page.getByRole("tab", { name: "Поисковые кластеры" }).click();
  await expect(page.getByTestId("cluster-table")).toContainText("Не применимо");

  await page.goto("#/bidder?marketplace=ozon&accountId=oz-1");
  await page.getByRole("tab", { name: "Поисковые кластеры" }).click();
  await expect(page.getByTestId("cluster-table")).toContainText("Не применимо");

  // 9. Decision Memory tab
  await page.goto("#/bidder");
  await page.getByRole("tab", { name: "Память решений" }).click();
  const timeline = page.getByTestId("decision-timeline");
  await expect(timeline).toContainText("Ставка скорректирована с учётом целевого ДРР 12%");
  await expect(timeline).toContainText("Оборачиваемость ниже порога");
  await expect(timeline).toContainText("Буст продаж увеличен до 7.5%");

  await timeline.getByRole("button", { name: "Снимок метрик" }).first().click();
  await expect(timeline).toContainText("avg_order_check_rub");

  await timeline.getByLabel("Фильтр по действию").selectOption("standby");
  await expect(timeline).toContainText("Оборачиваемость ниже порога");
  await expect(timeline).not.toContainText("Буст продаж увеличен до 7.5%");

  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});

test("RBAC viewer role is read-only on Bidder v2 and emits zero write requests or console errors", async ({ page }) => {
  const writes = [];
  const pageErrors = [];
  const consoleErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });

  await setupBidderMock(page, {
    role: "viewer",
    onWrite: (w) => writes.push(w),
  });
  await signIn(page, VIEWER_KEY);

  await expect(page.locator("main")).toContainText("Режим чтения (viewer)");
  await expect(page.getByRole("button", { name: "Сбросить авто-паузу" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Симулировать шаг" })).toHaveCount(0);
  await expect(page.locator('[data-tour="delete"]')).toHaveCount(0);

  await page.getByRole("tab", { name: "Поисковые кластеры" }).click();
  await expect(page.getByTestId("cluster-table")).toContainText("термокружка стальная");
  await expect(page.getByRole("button", { name: "Исключить" })).toHaveCount(0);

  expect(writes).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
