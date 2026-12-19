import { expect, test } from "@playwright/test";

const USER_KEY = "bsk_0123456789abcdef_user-secret";

const principal = {
  principal_id: "u-1",
  organization_id: "acme",
  role: "viewer",
  scopes: ["read:analytics"],
  auth_method: "user_key",
  name: "Ann Viewer",
  email: "ann@example.com",
  api_key_expires_at: null,
};

function json(route, status, body) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

async function mockApi(page, { seenKeys = [] } = {}) {
  await page.route("**/health/**", (route) => json(route, 200, { status: "ok" }));
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const key = request.headers()["x-api-key"] || "";
    seenKeys.push({ url: request.url(), key });
    const path = new URL(request.url()).pathname;
    if (path.endsWith("/auth/setup") && request.method() === "GET") return json(route, 200, { required: false });
    if (path.endsWith("/auth/login")) {
      const body = request.postDataJSON();
      if (body.email === "ann@example.com" && body.password === "correct horse") return json(route, 200, { token: USER_KEY });
      return json(route, 401, { detail: "wrong", error: { code: "unauthorized", message: "wrong", details: [] } });
    }
    if (!key) {
      return json(route, 401, { detail: "missing api key", error: { code: "unauthorized", message: "missing api key", details: [] } });
    }
    if (path.endsWith("/auth/logout")) return json(route, 200, { ok: true });
    if (path.endsWith("/users/me")) return json(route, 200, principal);
    // platform-only endpoints answer a valid non-platform key with 403 (a 401 would sign out)
    if (path.includes("/admin/")) {
      return json(route, 403, { detail: "platform admin only", error: { code: "forbidden", message: "platform admin only", details: [] } });
    }
    if (path.endsWith("/accounts")) return json(route, 200, [{ account_id: "default", marketplace: "wb", organization_id: "acme", title: "Main" }]);
    if (path.includes("/insights/")) return json(route, 200, []);
    return json(route, 200, { items: [], pagination: { limit: 1000, offset: 0, returned: 0, next_offset: null, has_more: false } });
  });
}

async function signInWithKey(page) {
  await page.goto("#/dashboard");
  await page.evaluate((key) => sessionStorage.setItem("bormostats_api_key", key), USER_KEY);
  await page.reload();
}

async function openSettings(page) {
  await page.getByRole("link", { name: /Настройки|Settings/ }).click();
}

test("without a session the sign-in form is shown and no data is requested", async ({ page }) => {
  const seenKeys = [];
  await mockApi(page, { seenKeys });
  await page.goto("#/dashboard");
  await expect(page.getByRole("button", { name: /Войти|Sign in/ })).toBeVisible();
  expect(seenKeys.filter((s) => s.url.includes("/sales/"))).toEqual([]);
});

test("a wrong password is refused and keeps the form", async ({ page }) => {
  await mockApi(page);
  await page.goto("#/dashboard");
  await page.getByLabel(/E-mail/).fill("ann@example.com");
  await page.getByLabel(/Пароль|Password/).fill("nope");
  await page.getByRole("button", { name: /Войти|Sign in/ }).click();
  await expect(page.getByText(/Неверный e-mail или пароль|Wrong e-mail or password/)).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.getItem("bormostats_api_key"))).toBeNull();
});

test("signing in sends the session token with every request", async ({ page }) => {
  const seenKeys = [];
  await mockApi(page, { seenKeys });
  await page.goto("#/dashboard");
  await page.getByLabel(/E-mail/).fill("ann@example.com");
  await page.getByLabel(/Пароль|Password/).fill("correct horse");
  await page.getByRole("button", { name: /Войти|Sign in/ }).click();
  await openSettings(page);
  await expect(page.getByText(/Ann Viewer/)).toBeVisible();

  await page.goto("#/sales");
  await expect.poll(() => seenKeys.some((s) => s.url.includes("/sales/daily") && s.key === USER_KEY)).toBe(true);
  // a session is remembered on this device (30 days), and only under its own key
  const stored = await page.evaluate(() => Object.keys(localStorage).filter((k) => localStorage.getItem(k)?.includes("bsk_")));
  expect(stored).toEqual(["bormostats_api_key"]);
});

test("platform-only pages are hidden and show the API's denial", async ({ page }) => {
  await mockApi(page);
  await signInWithKey(page);
  await expect(page.getByRole("link", { name: /Запуски задач|Task runs/ })).toHaveCount(0);
  await page.goto("#/taskRuns");
  await expect(page.getByText(/HTTP 403/)).toBeVisible();
  // a 403 does not sign the user out
  expect(await page.evaluate(() => sessionStorage.getItem("bormostats_api_key"))).toBe(USER_KEY);
});

test("settings open in main, scroll independently, and are absent from the sidebar", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 520 });
  await mockApi(page);
  await signInWithKey(page);
  await openSettings(page);
  const settingsPage = page.locator('main [data-page="settings"]');
  const signOut = settingsPage.getByRole("button", { name: /Выйти|Sign out/ });
  await expect(settingsPage).toBeVisible();
  await expect(page.locator("aside").getByLabel(/API-ключ|API key/)).toHaveCount(0);
  await expect(page.locator("aside").getByRole("link", { name: /Настройки|Settings/ })).toHaveAttribute("aria-current", "page");
  await signOut.scrollIntoViewIfNeeded();
  await expect(signOut).toBeInViewport({ ratio: 1 });
  await expect(page.getByRole("navigation").getByRole("link").first()).toBeInViewport();
  await page.getByRole("link", { name: /Дашборд|Dashboard/ }).click();
  await expect(settingsPage).toBeHidden();
  await expect(page.locator('main [data-page="dashboard"]')).toBeVisible();
});

test("warehouse fields follow the card width, not the browser width", async ({ page }) => {
  await mockApi(page);
  await page.route("**/users/me", (route) => json(route, 200, { ...principal, role: "owner" }));
  await page.route("**/marketplace-credentials", (route) => json(route, 200, []));
  await page.route("**/api/v1/integrations/**", (route) => json(route, 200, []));
  await signInWithKey(page);
  await page.goto("#/settings");
  await expect(page.locator("aside").getByLabel("URL сервера BormoSklad")).toHaveCount(0);
  const fields = async (container) => {
    const inputs = container.getByLabel("URL сервера BormoSklad").or(container.getByLabel(/Код привязки/));
    await expect(inputs).toHaveCount(2);
    const [url, code] = await inputs.evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().toJSON()));
    return { url, code };
  };
  await page.setViewportSize({ width: 1280, height: 900 });
  const full = await fields(page.locator("main"));
  expect(full.code.y).toBeCloseTo(full.url.y);
  expect(full.code.x).toBeGreaterThan(full.url.x + full.url.width);
  await page.setViewportSize({ width: 375, height: 812 });
  const narrow = await fields(page.locator("main"));
  expect(narrow.code.y).toBeGreaterThan(narrow.url.y + narrow.url.height);
  expect(narrow.code.width).toBe(narrow.url.width);
});

test("the tour menu keeps equal insets around actions with a long page title", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await mockApi(page);
  await signInWithKey(page);
  await page.goto("#/economics");
  await page.getByRole("button", { name: "Пройти обучение", exact: true }).click();
  const menu = page.getByRole("group", { name: "Экономика по артикулам" });
  for (const width of [1599, 320]) {
    await page.setViewportSize({ width, height: 901 });
    const box = await menu.boundingBox();
    const button = await menu.getByRole("button", { name: "Пройти обучение по странице" }).boundingBox();
    expect(button.x - box.x).toBeCloseTo(box.x + box.width - button.x - button.width);
    expect(await menu.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
  }
});

test("history translates dataset labels and keeps their API identifiers", async ({ page }) => {
  await mockApi(page);
  await page.route("**/history/repos", (route) => json(route, 200, { items: [
    { repo: "sales" }, { repo: "stocks", entities: 0, commits: 0 },
  ] }));
  await signInWithKey(page);
  await page.goto("#/history");
  const datasets = page.getByRole("combobox", { name: "Данные" });
  await expect(datasets.locator("option")).toHaveText(["Продажи", "Остатки"]);
  await datasets.click();
  await expect(datasets.getByRole("option", { name: "Остатки" })).toBeVisible();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Escape");
  await expect(datasets).toHaveValue("sales");
  await datasets.click();
  await datasets.getByRole("option", { name: "Остатки" }).click();
  await expect(datasets).toHaveValue("stocks");
  await expect(page.locator("main")).toContainText("0 записей, 0 версий");
  await expect(page.locator("main")).not.toContainText("undefined");
});

test("Escape closes the month selector before the date range dialog", async ({ page }) => {
  await mockApi(page);
  await signInWithKey(page);
  await page.locator(".date-range-trigger").click();
  const calendar = page.locator(".date-range-panel");
  const month = calendar.getByRole("combobox").first();
  await month.click();
  await page.keyboard.press("Escape");
  await expect(calendar).toBeVisible();
  await expect(month).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(calendar).toHaveCount(0);
});

test("sign out clears the key and returns to the sign-in form", async ({ page }) => {
  await mockApi(page);
  await signInWithKey(page);
  await openSettings(page);
  await page.getByRole("button", { name: /Выйти|Sign out/ }).click();
  await expect(page.getByRole("button", { name: /Войти|Sign in/ })).toBeVisible();
  const left = await page.evaluate(() => [sessionStorage.getItem("bormostats_api_key"), localStorage.getItem("bormostats_api_key")]);
  expect(left).toEqual([null, null]);
});

test("a cross-origin API base is rejected in production builds", async ({ page }) => {
  await mockApi(page);
  await signInWithKey(page);
  await openSettings(page);
  const baseInput = page.getByLabel("API Base URL");
  await baseInput.fill("https://evil.example.com");
  await baseInput.blur();
  await expect(page.getByRole("alert")).toContainText(/VITE_ALLOWED_API_ORIGINS/);
});

function priceRow(offerId, target) {
  return {
    marketplace: "wb", account_id: "default", offer_id: offerId, product_id: offerId, title: `Товар ${offerId}`, image_url: null,
    list_price: 1000, seller_discount_pct: 50, seller_price: 500, mp_discount_pct: 20, mp_discount_scope: "product",
    mp_discount_samples: 5, buyer_price: 400, commission_pct: 30, commission_rub: 150, acquiring_rub: 0, logistics_rub: 70,
    fees_rub: 220, cost_price: null, margin_rub: null, margin_pct: null, breakeven_price: null, min_price: null,
    auto_actions_enabled: null, price_seen_at: null, rule_id: target ? `r-${offerId}` : null, mode: target ? "buyer_price" : null,
    target_price: target, rule_is_active: target ? true : null, rule_dry_run: target ? true : null, target_gap_pct: null,
  };
}

async function templateSheet(page, button) {
  const [download] = await Promise.all([page.waitForEvent("download"), button.click()]);
  const bytes = await (await download.createReadStream()).toArray();
  // the zip is stored uncompressed, so the sheet's XML is readable as is
  const text = Buffer.concat(bytes).toString("utf8");
  return text.slice(text.indexOf("<sheetData>"), text.indexOf("</sheetData>"));
}

test("a selected offer scrolls the price table without moving the document", async ({ page }) => {
  await page.setViewportSize({ width: 1599, height: 901 });
  await mockApi(page);
  const rows = Array.from({ length: 28 }, (_, i) => ({
    ...priceRow(`sku${i}`, 450), marketplace: "ozon", mp_discount_samples: 0, mp_discount_pct: null,
  }));
  await page.route("**/pricing/breakdown", (route) => json(route, 200, rows));
  await signInWithKey(page);
  await page.goto("#/pricing?mp=ozon&offer=default%3Asku18");
  const selected = page.locator('[data-row-key="default:sku18"]');
  await expect(selected).toBeInViewport();
  await selected.getByLabel("Желаемая цена sku18").focus();
  const table = page.locator("main .table-scroll");
  await expect.poll(() => table.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
  for (const height of [901, 620]) {
    await page.setViewportSize({ width: 1599, height });
    const scrollAreas = await page.evaluate(() => {
      const areas = [document.scrollingElement, ...document.querySelectorAll("main div")];
      return areas.filter((el) => el.scrollHeight > el.clientHeight + 1 &&
        (el === document.scrollingElement || getComputedStyle(el).overflowY === "auto")).length;
    });
    expect(scrollAreas).toBe(1);
    expect(await page.evaluate(() => document.scrollingElement.scrollHeight)).toBe(height);
  }
});

test("price templates hold only the headers and an upload marks the loaded articles", async ({ page }) => {
  await mockApi(page);
  let imported = false;
  await page.route("**/api/v1/pricing/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/breakdown")) return json(route, 200, [priceRow("btn1", null), priceRow("btn2", imported ? 450 : null)]);
    if (path.endsWith("/status")) return json(route, 200, { marketplace_actions_enabled: true });
    if (path.endsWith("/targets/import")) {
      expect(route.request().postDataJSON()).toEqual({ marketplace: "wb", text: "Артикул продавца\tЖелаемая цена\nbtn2\t450" });
      imported = true;
      return json(route, 200, { imported: 1, errors: [], not_found: [], updated: ["btn2"] });
    }
    return json(route, 200, []);
  });
  await signInWithKey(page);
  await page.goto("#/pricing");
  // the breakdown opens on the choice of a marketplace
  await page.getByRole("button", { name: /Цены на Wildberries/ }).click();
  await expect(page.getByRole("button", { name: "Сменить площадку" })).toBeVisible();

  const prices = await templateSheet(page, page.getByRole("button", { name: "Шаблон Excel" }));
  expect(prices.match(/<c /g)).toHaveLength(2);
  expect(prices).toContain("Артикул продавца");
  expect(prices).toContain("Желаемая цена для МП (WB)");

  await page.locator('input[type="file"]').setInputFiles({
    name: "цены.csv",
    mimeType: "text/csv",
    buffer: Buffer.from("Артикул продавца;Желаемая цена\nbtn2;450\n"),
  });
  await expect(page.getByText("загружено из файла")).toHaveCount(1);
  await expect(page.getByLabel("Желаемая цена btn2")).toHaveValue("450");
  await page.getByLabel(/Показать только загруженные \(1\)/).check();
  await expect(page.getByLabel("Желаемая цена btn1")).toHaveCount(0);

  // the tab, not the sort button of the cost column
  await page.getByRole("button", { name: "Себестоимость" }).first().click();
  const costs = await templateSheet(page, page.getByRole("button", { name: "Шаблон Excel" }));
  expect(costs.match(/<c /g)).toHaveLength(2);
  expect(costs).toContain("Себестоимость");
});

test("viewer role loads dashboard safely even when daily pnl returns 403", async ({ page }) => {
  await mockApi(page);
  await page.route("**/api/v1/pnl/daily**", (route) =>
    json(route, 403, { detail: "manager role required", error: { code: "forbidden", message: "manager role required" } })
  );
  await signInWithKey(page);
  await page.goto("#/dashboard");
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(page.locator("h2, h3").first()).toBeVisible();
});


test("page tours follow navigation, support keyboard controls and never submit forms", async ({ page }) => {
  await mockApi(page);
  const writes = [];
  page.on("request", (request) => {
    if (request.method() !== "GET" && request.url().includes("/api/")) writes.push(request.url());
  });
  const start = async () => {
    await page.getByRole("button", { name: "Пройти обучение", exact: true }).click();
    await page.getByRole("button", { name: "Пройти обучение по странице" }).click();
  };
  await page.goto("#/dashboard");
  await start();
  await expect(page.getByRole("dialog", { name: "Вход в BormoStats" })).toBeVisible();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("dialog", { name: "Электронная почта" })).toBeVisible();
  await page.getByRole("button", { name: "Назад" }).click();
  await expect(page.getByRole("dialog", { name: "Вход в BormoStats" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator("#root")).not.toHaveAttribute("inert", "");
  await signInWithKey(page);
  await start();
  await expect(page.getByRole("dialog", { name: "Как дела у магазина" })).toBeVisible();
  await page.goto("#/sales");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await start();
  await expect(page.getByRole("dialog", { name: "Разберите продажи" })).toBeVisible();
  for (let i = 0; i < 20; i++) {
    const next = page.getByRole("dialog").locator(".step-next");
    const last = (await next.innerText()) === "Готово";
    await next.click();
    if (last) break;
  }
  await expect(page.getByRole("button", { name: "Пройти обучение", exact: true })).toBeFocused();
  expect(writes).toEqual([]);
});

test("reduced motion keeps tour progress without animated transitions", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await mockApi(page);
  await page.goto("#/dashboard");
  await page.getByRole("button", { name: "Пройти обучение", exact: true }).click();
  await page.getByRole("button", { name: "Пройти обучение по странице" }).click();
  const progress = page.locator(".tour-progress > div");
  const width = () => progress.evaluate((bar) => bar.getBoundingClientRect().width);
  const first = await width();
  expect(first).toBeGreaterThan(0);
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("dialog", { name: "Электронная почта" })).toBeVisible();
  expect(await width()).toBeCloseTo(first * 2, 1);
  const animations = await page.locator(".page-tour, .page-tour-overlay").evaluateAll((nodes) =>
    nodes.flatMap((node) => node.getAnimations({ subtree: true })).length,
  );
  expect(animations).toBe(0);
  await page.keyboard.press("ArrowLeft");
  await expect(page.getByRole("dialog", { name: "Вход в BormoStats" })).toBeVisible();
  expect(await width()).toBeCloseTo(first, 1);
});

test("dismissing the menu and hiding tours across pages are separate choices", async ({ page }) => {
  await mockApi(page);
  await signInWithKey(page);
  const trigger = page.getByRole("button", { name: "Пройти обучение", exact: true });
  const prompt = page.getByRole("dialog", { name: "Закрыть обучение?" });
  const closeMenu = async () => {
    await trigger.click();
    await page.getByRole("button", { name: "Закрыть", exact: true }).click();
    await expect(prompt).toBeVisible();
  };
  await closeMenu();
  await prompt.getByText("Отмена").click();
  await expect(page.getByRole("button", { name: "Пройти обучение по странице" })).toBeVisible();
  await page.keyboard.press("Escape");
  await closeMenu();
  await prompt.getByRole("button", { name: "Закрыть" }).click();
  await expect(trigger).toBeVisible();
  await closeMenu();
  await prompt.getByRole("checkbox").check();
  await prompt.getByRole("button", { name: "Скрыть кнопку" }).click();
  await expect(trigger).toHaveCount(0);
  await page.goto("#/sales");
  await page.reload();
  await expect(page.locator("main h1")).toBeVisible();
  await expect(trigger).toHaveCount(0);
  await openSettings(page);
  await page.getByRole("button", { name: "Вернуть кнопку обучения" }).click();
  await expect(trigger).toBeVisible();
});

test("question mark opens the tour menu outside inputs and completed tours persist with reset", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await mockApi(page);
  await signInWithKey(page);
  await page.goto("#/sales");

  // Typing "?" inside a table filter input must not open the tour menu.
  const filterInput = page.locator("main input").first();
  if (await filterInput.count()) {
    await filterInput.focus();
    await page.keyboard.type("?");
    await expect(page.getByRole("group", { name: "Продажи" })).toHaveCount(0);
    await filterInput.blur();
  }

  await page.keyboard.press("?");
  const menu = page.getByRole("group", { name: "Продажи" });
  await expect(menu).toBeVisible();
  await expect(menu).toContainText("Пройдено: 0 из 25");
  await menu.getByRole("button", { name: "Пройти обучение по странице" }).click();

  for (let i = 0; i < 20; i++) {
    const next = page.getByRole("dialog").locator(".step-next");
    const last = (await next.innerText()) === "Готово";
    await next.click();
    if (last) break;
  }

  await page.getByRole("button", { name: "Пройти обучение", exact: true }).click();
  await expect(menu).toContainText("Пройдено: 1 из 25");
  await expect(menu).toContainText("Пройдено");
  await expect(menu.getByRole("button", { name: "Пройти ещё раз" })).toBeVisible();

  await page.reload();
  await page.getByRole("button", { name: "Пройти обучение", exact: true }).click();
  await expect(menu).toContainText("Пройдено: 1 из 25");

  await menu.getByRole("button", { name: "Сбросить" }).click();
  await expect(menu).toContainText("Пройдено: 0 из 25");
  await expect(menu.getByRole("button", { name: "Пройти обучение по странице" })).toBeVisible();
});

test("settings preserve unsaved values across navigation, close mobile drawer, and emit no errors", async ({ page }) => {
  const pageErrors = [];
  const consoleErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });

  await mockApi(page);
  await page.route("**/users/me", (route) => json(route, 200, { ...principal, role: "owner", organization_name: "Initial Shop" }));
  await page.route("**/users/me/organization", (route) => {
    const body = route.request().postDataJSON();
    return json(route, 200, { name: body.name });
  });
  await page.route("**/marketplace-credentials", (route) =>
    json(route, 200, [
      { marketplace: "wb", manageable: true, revision: 1, configured: {}, source: "db" },
      { marketplace: "ozon", manageable: true, revision: 1, configured: {}, source: "db" },
      { marketplace: "ym", manageable: true, revision: 1, configured: {}, source: "db" },
    ]),
  );
  await page.route("**/reviews/settings", (route) =>
    json(route, 200, { auto_enabled: false, llama_cpp_enabled: false, modes: {}, text_modes: {} }),
  );
  await page.route("**/bridge/status", (route) => json(route, 200, { connected: false, sync_options: {} }));

  await page.setViewportSize({ width: 375, height: 812 });
  await signInWithKey(page);
  await page.getByRole("button", { name: /Открыть меню|Open menu/ }).click();
  await openSettings(page);

  await expect(page.locator("main h1")).toHaveText(/Настройки|Settings/);
  await expect(page.locator("aside")).toHaveClass(/-translate-x-full/);
  await expect(page.locator('[data-tour="period"]')).toHaveCount(0);
  await expect(page.locator('[data-tour="freshness"]')).toHaveCount(0);

  await page.setViewportSize({ width: 1280, height: 800 });
  const settingsPage = page.locator('main [data-page="settings"]');
  await expect(settingsPage.getByText(/Подключение маркетплейсов|Marketplace connections/)).toBeVisible();
  await expect(settingsPage.getByText("BormoSklad ERP")).toBeVisible();
  await expect(settingsPage.locator("summary", { hasText: /Wildberries/ })).toBeVisible();
  await expect(settingsPage.locator("summary", { hasText: /Ozon/ })).toBeVisible();
  await expect(settingsPage.locator("summary", { hasText: /Яндекс Маркет|Yandex Market/ })).toBeVisible();

  const shopInput = settingsPage.getByLabel(/Название магазина|Shop name/);
  await shopInput.fill("Draft Shop");

  // Unsaved marketplace input across WB/Ozon/YM persists across category tabs and route switches.
  const ymSummary = settingsPage.locator("summary", { hasText: /Яндекс Маркет|Yandex Market/ });
  await ymSummary.click();
  const ymKeyInput = settingsPage.getByLabel(/API-ключ Яндекс Маркета|Yandex Market API key/);
  await ymKeyInput.fill("ym-draft-secret");

  await settingsPage.getByRole("tab", { name: /Учётная запись и API|Account & API/ }).click();
  await expect(shopInput).toBeHidden();
  await expect(ymKeyInput).toBeHidden();
  await settingsPage.getByRole("tab", { name: /Все разделы|All/ }).click();
  await expect(shopInput).toHaveValue("Draft Shop");
  await expect(ymKeyInput).toHaveValue("ym-draft-secret");

  await page.getByRole("link", { name: /^(Продажи|Sales)$/ }).click();
  await expect(page.locator('main [data-page="sales"]')).toBeVisible();
  await expect(settingsPage).toBeHidden();

  await openSettings(page);
  await expect(settingsPage).toBeVisible();
  await expect(shopInput).toHaveValue("Draft Shop");
  await expect(ymKeyInput).toHaveValue("ym-draft-secret");

  const saveShopBtn = settingsPage.locator("form").first().getByRole("button", { name: /Сохранить|Save/ });
  await saveShopBtn.click();
  await expect(page.locator("header")).toContainText("Draft Shop");
  await expect(saveShopBtn).toBeDisabled();
  await shopInput.fill("Initial Shop");
  await expect(saveShopBtn).toBeEnabled();

  // Switch UI language to English and verify YM label localizes alongside WB and Ozon.
  await page.locator("header").getByRole("button", { name: /Язык|Language/ }).click();
  await expect(settingsPage.locator("summary", { hasText: "Yandex Market" })).toBeVisible();

  // Trailing slash keeps FreshnessBanner hidden on /settings/.
  await page.goto("#/settings/");
  await expect(page.locator('[data-tour="freshness"]')).toHaveCount(0);

  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
