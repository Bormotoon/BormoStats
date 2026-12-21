import { expect, test } from "@playwright/test";

const USER_KEY = "bsk_wave3_e2e_test_key";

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

function makeMonthlyCashflow(mp) {
  const mk = mp || "all";
  const mult = mk === "all" ? 1 : mk === "wb" ? 0.45 : mk === "ozon" ? 0.35 : 0.2;
  const inflows = Math.round(900000 * mult);
  const outflows = Math.round(520000 * mult);
  const net = inflows - outflows;
  const opening = 250000;
  const closing = opening + net;
  const row = {
    month: "2026-10",
    opening_cash_rub: opening,
    operating_inflows_rub: inflows,
    operating_outflows_rub: Math.round(420000 * mult),
    operating_net_rub: inflows - Math.round(420000 * mult),
    investing_inflows_rub: 0,
    investing_outflows_rub: Math.round(50000 * mult),
    investing_net_rub: -Math.round(50000 * mult),
    financing_inflows_rub: 0,
    financing_outflows_rub: Math.round(50000 * mult),
    financing_net_rub: -Math.round(50000 * mult),
    total_inflows_rub: inflows,
    total_outflows_rub: outflows,
    net_cashflow_rub: net,
    closing_cash_rub: closing,
    reconciliation_ok: true,
    by_marketplace: {
      wb: mk === "all" || mk === "wb" ? 210000 : 0,
      ozon: mk === "all" || mk === "ozon" ? 165000 : 0,
      ym: mk === "all" || mk === "ym" ? 95000 : 0,
      unallocated: -90000,
    },
    by_category: { payout: inflows, supplier: outflows },
  };
  return { months: [row], totals: row };
}

function makeCalendar(horizonDays) {
  const gapMin = horizonDays >= 60 ? -48000 : -24500;
  return {
    as_of_date: "2026-10-20",
    horizon_days: horizonDays,
    starting_cash_rub: 180000,
    min_projected_cash_rub: gapMin,
    min_projected_date: "2026-10-28",
    has_cash_gap: true,
    cash_gaps: [
      {
        start_date: "2026-10-27",
        end_date: "2026-10-30",
        worst_date: "2026-10-28",
        min_balance_rub: gapMin,
        shortfall_rub: Math.abs(gapMin),
        drivers: ["Оплата поставщику (Партия #14)", "Платёж по кредиту Т-Банк"],
      },
    ],
    daily_projection: [
      {
        day: "2026-10-20",
        opening_cash_rub: 180000,
        inflows_rub: 45000,
        outflows_rub: 20000,
        net_rub: 25000,
        closing_cash_rub: 205000,
        is_cash_gap: false,
        events: [
          {
            source_type: "planned",
            source_id: "pl-1",
            title: "Ожидаемая выплата площадки",
            category_group: "operating",
            category: "payout",
            counterparty: "Площадка",
            marketplace: "ozon",
            amount_rub: 45000,
          },
        ],
      },
      {
        day: "2026-10-28",
        opening_cash_rub: 15500,
        inflows_rub: 0,
        outflows_rub: 40000,
        net_rub: -40000,
        closing_cash_rub: gapMin,
        is_cash_gap: true,
        events: [
          {
            source_type: "loan_installment",
            source_id: "loan-1",
            title: "Платёж по кредиту Т-Банк",
            category_group: "financing",
            category: "loan_payment",
            counterparty: "Т-Банк",
            marketplace: "",
            amount_rub: -40000,
          },
        ],
      },
    ],
  };
}

function makeBalanceSheet(mp, multOverride, headcountOverride) {
  const mk = mp || "all";
  const mult = multOverride ? Number(multOverride) : 2.5;
  const hc = headcountOverride ? Number(headcountOverride) : 4;
  const wbAr = mk === "all" || mk === "wb" ? 140000 : 0;
  const ozAr = mk === "all" || mk === "ozon" ? 115000 : 0;
  const ymAr = mk === "all" || mk === "ym" ? 65000 : 0;
  const totalAr = wbAr + ozAr + ymAr;
  const invMp = 320000;
  const invOwn = 180000;
  const invTransit = 95000;
  const totalInv = invMp + invOwn + invTransit;
  const cash = 630000;
  const totalAssets = cash + totalAr + totalInv;
  const loansPrincipal = 400000;
  const taxPayable = 42000;
  const totalLiabilities = loansPrincipal + taxPayable;
  const equity = totalAssets - totalLiabilities;
  const ebitda12m = 2400000;

  return {
    as_of: "2026-10-20",
    organization_id: "acme",
    marketplace: mk,
    account_id: "",
    scope_note: mk === "all" ? "Консолидированный баланс организации" : `Фильтр по площадке: ${mk}`,
    assets: {
      cash_rub: cash,
      cash_scope: "organization_level",
      receivable: {
        wb_rub: wbAr,
        wb_for_withdraw_rub: wbAr ? 95000 : null,
        ozon_rub: ozAr,
        ym_rub: ymAr,
        total_rub: totalAr,
        accounts: [
          ...(wbAr
            ? [
                {
                  marketplace: "wb",
                  account_id: "wb-1",
                  account_title: "WB Demo",
                  receivable_rub: wbAr,
                  for_withdraw_rub: 95000,
                  for_withdraw_display: "95 000,00 ₽",
                  as_of_source: "2026-10-20",
                  source: "raw_marketplace_balance",
                  note: "",
                },
              ]
            : []),
          ...(ozAr
            ? [
                {
                  marketplace: "ozon",
                  account_id: "oz-1",
                  account_title: "Ozon Demo",
                  receivable_rub: ozAr,
                  for_withdraw_rub: null,
                  for_withdraw_display: "Не применимо",
                  as_of_source: "2026-10-20",
                  source: "raw_ozon_finance_balance",
                  note: "",
                },
              ]
            : []),
          ...(ymAr
            ? [
                {
                  marketplace: "ym",
                  account_id: "ym-1",
                  account_title: "YM Demo",
                  receivable_rub: ymAr,
                  for_withdraw_rub: null,
                  for_withdraw_display: "Не применимо",
                  as_of_source: "2026-10-20",
                  source: "raw_ym_agent_reports",
                  note: "",
                },
              ]
            : []),
        ],
      },
      inventory: {
        mp_warehouse_rub: invMp,
        own_warehouse_rub: invOwn,
        in_transit_rub: invTransit,
        total_rub: totalInv,
        own_warehouse_scope: "organization_level",
        in_transit_scope: "organization_level",
        by_marketplace: [
          { marketplace: "wb", account_id: "wb-1", mp_warehouse_rub: 120000, source: "mrt_stock_daily" },
          { marketplace: "ozon", account_id: "oz-1", mp_warehouse_rub: 125000, source: "mrt_stock_daily" },
          { marketplace: "ym", account_id: "ym-1", mp_warehouse_rub: 75000, source: "mrt_stock_daily" },
        ],
      },
      total_assets_rub: totalAssets,
    },
    liabilities: {
      loans_principal_rub: loansPrincipal,
      loans_scope: "organization_level",
      tax_accrued_rub: 72000,
      tax_paid_rub: 30000,
      tax_payable_rub: taxPayable,
      vat_accrued_rub: 0,
      vat_paid_rub: 0,
      vat_payable_rub: 0,
      accounts_payable_rub: 0,
      total_liabilities_rub: totalLiabilities,
    },
    equity: {
      equity_rub: equity,
      equity_prev_month_rub: equity - 85000,
      equity_mom_growth_rub: 85000,
      equity_mom_growth_pct: 7.9,
    },
    kpis: {
      revenue_12m_rub: 9600000,
      ebitda_12m_rub: ebitda12m,
      net_profit_12m_rub: 1800000,
      ebitda_multiplier: mult,
      valuation_rub: ebitda12m * mult,
      credit_load_pct: (loansPrincipal / totalAssets) * 100,
      headcount: hc,
      payroll_monthly_rub: 320000,
      net_profit_12m_per_employee_rub: 1800000 / hc,
      net_profit_monthly_per_employee_rub: 150000 / hc,
      payroll_per_employee_rub: 320000 / hc,
    },
    reconciliation: {
      period_from: "2026-10-01",
      period_to: "2026-10-20",
      pnl_net_profit_period_rub: 185000,
      dds_operating_net_rub: 162000,
      ar_delta_rub: 28000,
      inventory_delta_rub: -5000,
      tax_payable_delta_rub: 0,
      working_capital_delta_rub: 23000,
      balance_equation_diff_rub: 0,
      checks: [
        {
          name: "balance_identity",
          title: "Тождество баланса (Активы = Пассивы + Капитал)",
          status: "ok",
          diff_rub: 0,
          expected_rub: totalAssets,
          actual_rub: totalLiabilities + equity,
          detail: "Активы точно равны сумме обязательств и собственного капитала.",
        },
        {
          name: "cash_dds_sync",
          title: "Сверка остатка ДС с журналом ДДС",
          status: "ok",
          diff_rub: 0,
          expected_rub: cash,
          actual_rub: cash,
          detail: "Денежные остатки на счетах совпадают с ДДС.",
        },
        {
          name: "pnl_dds_bridge",
          title: "Мост P&L ↔ Операционный ДДС",
          status: "ok",
          diff_rub: 0,
          expected_rub: 185000,
          actual_rub: 185000,
          detail: "Чистая прибыль P&L согласована с операционным ДДС с учётом оборотного капитала.",
        },
      ],
    },
  };
}

async function setupWave3Mocks(page, { role = "owner", onApiCall = null } = {}) {
  const cashAccounts = [
    {
      cash_account_id: "main",
      organization_id: "acme",
      name: "Основной счёт",
      kind: "bank",
      currency: "RUB",
      opening_balance_rub: 250000,
      opening_date: "2026-10-01",
      current_balance_rub: 630000,
      is_active: true,
    },
  ];

  const operations = [
    {
      op_id: "op-1",
      organization_id: "acme",
      cash_account_id: "main",
      op_date: "2026-10-15",
      amount_rub: 320000,
      category_group: "operating",
      category: "payout",
      counterparty: "Ozon",
      marketplace: "ozon",
      account_id: "oz-1",
      source: "mp_auto_payout",
      external_ref: "mp_payout:ozon:oz-1:2026-10-15",
      comment: "Выплата площадки",
    },
    {
      op_id: "op-2",
      organization_id: "acme",
      cash_account_id: "main",
      op_date: "2026-10-18",
      amount_rub: -140000,
      category_group: "operating",
      category: "supplier",
      counterparty: "ООО Поставщик",
      marketplace: "",
      account_id: "",
      source: "manual",
      external_ref: "",
      comment: "Закупка партии",
    },
  ];

  const loans = [
    {
      instrument_id: "loan-bullet",
      organization_id: "acme",
      kind: "loan",
      counterparty: "Инвестиционный фонд (Bullet)",
      cash_account_id: "main",
      principal_rub: 200000,
      received_date: "2026-10-01",
      term_months: 12,
      annual_rate_pct: 18,
      repayment_type: "bullet_end",
      monthly_interest_pnl_rub: 3000,
      monthly_cashflow_dds_rub: 3000,
      remaining_principal_rub: 200000,
      status: "active",
      comment: "Тело в конце срока",
    },
    {
      instrument_id: "loan-annuity",
      organization_id: "acme",
      kind: "loan",
      counterparty: "Т-Банк (Аннуитет)",
      cash_account_id: "main",
      principal_rub: 120000,
      received_date: "2026-09-01",
      term_months: 12,
      annual_rate_pct: 20,
      repayment_type: "annuity",
      monthly_interest_pnl_rub: 2000,
      monthly_cashflow_dds_rub: 11116.14,
      remaining_principal_rub: 110883.86,
      status: "active",
      comment: "",
    },
    {
      instrument_id: "loan-diff",
      organization_id: "acme",
      kind: "credit_line",
      counterparty: "Альфа-Банк (Дифф.)",
      cash_account_id: "main",
      principal_rub: 120000,
      received_date: "2026-09-01",
      term_months: 12,
      annual_rate_pct: 18,
      repayment_type: "differentiated",
      monthly_interest_pnl_rub: 1800,
      monthly_cashflow_dds_rub: 11800,
      remaining_principal_rub: 110000,
      status: "active",
      comment: "",
    },
  ];

  const batches = [
    {
      batch_id: "batch-1",
      organization_id: "acme",
      marketplace: "",
      account_id: "",
      product_id: "",
      offer_id: "ART-101",
      size: "",
      batch_date: "2026-10-05",
      stage: "own_warehouse",
      qty_initial: 100,
      qty_remaining: 80,
      purchase_rub: 40000,
      inbound_logistics_rub: 5000,
      fulfillment_rub: 3000,
      packaging_rub: 2000,
      other_cost_rub: 0,
      unit_landed_cost_rub: 500,
      total_landed_cost_rub: 50000,
      remaining_value_rub: 40000,
      source: "manual",
      external_ref: "",
      comment: "Октябрьская партия",
    },
  ];

  let accountingSettings = {
    organization_id: "acme",
    cogs_method: "flat",
    ebitda_multiplier: 2.5,
    headcount: 4,
    payroll_monthly_rub: 320000,
    tax_reserve_rate_pct: 6,
  };

  const snapshots = [
    {
      snapshot_month: "2026-09-30",
      organization_id: "acme",
      cash_rub: 500000,
      receivable_wb_rub: 120000,
      receivable_ozon_rub: 95000,
      receivable_ym_rub: 50000,
      receivable_total_rub: 265000,
      inventory_mp_rub: 300000,
      inventory_own_rub: 170000,
      inventory_in_transit_rub: 80000,
      inventory_total_rub: 550000,
      total_assets_rub: 1315000,
      loans_principal_rub: 420000,
      tax_payable_rub: 35000,
      total_liabilities_rub: 455000,
      equity_rub: 860000,
      valuation_rub: 5600000,
    },
  ];

  const principalPayload = {
    principal_id: `u-${role}`,
    organization_id: "acme",
    organization_name: "Demo Shop",
    role,
    scopes: role === "viewer" ? ["read:analytics"] : ["read:analytics", "write:settings"],
    auth_method: "user_key",
    name: `Demo ${role}`,
    email: `${role}@example.com`,
  };

  await page.route("**/health/**", (route) => json(route, 200, { status: "ok" }));
  await page.route("**/api/v1/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const method = req.method();
    onApiCall?.({ method, path, search: url.search });

    if (path.endsWith("/users/me") || path.endsWith("/auth/me")) {
      return json(route, 200, principalPayload);
    }
    if (path.endsWith("/accounts")) return json(route, 200, ACCOUNTS);
    if (path.endsWith("/freshness")) return json(route, 200, { marts: [] });
    if (path.endsWith("/bridge/status")) {
      return json(route, 200, { connected: true, peer_base_url: "http://sklad.local" });
    }

    // Stocks current
    if (path.endsWith("/stocks/current")) {
      return json(route, 200, {
        items: [
          {
            day: "2026-10-20",
            marketplace: "ozon",
            account_id: "oz-1",
            product_id: "80001",
            offer_id: "ART-101",
            title: "Термокружка стальная",
            warehouse_id: 1,
            warehouse_name: "Склад МП Москва",
            fulfillment_model: "FBO",
            stock_end: 120,
            avg_daily_sales_14d: 4,
            days_until_stockout: 30,
            reorder_qty: 0,
          },
        ],
        pagination: { limit: 2000, offset: 0, returned: 1, next_offset: null, has_more: false },
      });
    }

    // Supplies & Landed Cost
    if (path.endsWith("/supplies/settings")) {
      if (method === "GET") return json(route, 200, accountingSettings);
      accountingSettings = { ...accountingSettings, ...req.postDataJSON() };
      return json(route, 200, accountingSettings);
    }
    if (path.endsWith("/supplies/batches/sync-bridge")) {
      return json(route, 200, { synced: 3, created: 1, updated: 2, status: "ok", detail: "Synced from BormoSklad" });
    }
    if (path.endsWith("/supplies/batches/import")) {
      return json(route, 200, { imported: 2, skipped: 0, errors: [] });
    }
    if (path.endsWith("/supplies/batches")) {
      if (method === "GET") {
        return json(route, 200, {
          items: batches,
          summary: {
            total_batches: batches.length,
            total_qty_initial: batches.reduce((s, b) => s + b.qty_initial, 0),
            total_qty_remaining: batches.reduce((s, b) => s + b.qty_remaining, 0),
            total_landed_value_rub: batches.reduce((s, b) => s + b.remaining_value_rub, 0),
            by_stage: { in_transit: 0, own_warehouse: 40000, mp_warehouse: 0, written_off: 0 },
          },
          pagination: { limit: 500, offset: 0, total: batches.length },
        });
      }
      const body = req.postDataJSON();
      const total =
        Number(body.purchase_rub || 0) +
        Number(body.inbound_logistics_rub || 0) +
        Number(body.fulfillment_rub || 0) +
        Number(body.packaging_rub || 0) +
        Number(body.other_cost_rub || 0);
      const unit = body.qty_initial > 0 ? total / body.qty_initial : 0;
      const item = {
        ...body,
        batch_id: `batch-${batches.length + 1}`,
        organization_id: "acme",
        qty_remaining: body.qty_remaining ?? body.qty_initial,
        unit_landed_cost_rub: unit,
        total_landed_cost_rub: total,
        remaining_value_rub: unit * (body.qty_remaining ?? body.qty_initial),
        source: "manual",
      };
      batches.unshift(item);
      return json(route, 201, item);
    }
    if (path.endsWith("/supplies/export.xlsx")) {
      return xlsxFulfill(route, "supply_batches.xlsx");
    }

    // Cashflow endpoints
    if (path.endsWith("/cashflow/accounts")) {
      return json(route, 200, cashAccounts);
    }
    if (path.endsWith("/cashflow/monthly")) {
      return json(route, 200, makeMonthlyCashflow(url.searchParams.get("marketplace") || "all"));
    }
    if (path.endsWith("/cashflow/sync-payouts")) {
      return json(route, 200, {
        date_from: "2026-10-01",
        date_to: "2026-10-20",
        cash_account_id: "main",
        synced: 2,
        skipped_existing: 0,
        by_marketplace: {
          ozon: { synced: 1, skipped_existing: 0, total_amount_rub: 165000, status: "ok", note: "" },
          ym: { synced: 1, skipped_existing: 0, total_amount_rub: 95000, status: "ok", note: "" },
          wb: {
            synced: 0,
            skipped_existing: 0,
            total_amount_rub: 0,
            status: "no_direct_payout_feed",
            note: "Площадка не передаёт банковские платёжки напрямую; используйте импорт банковской выписки.",
          },
        },
      });
    }
    if (path.endsWith("/cashflow/operations/import")) {
      const body = req.postDataJSON();
      const detected = String(body.content || "").includes("1CClientBankExchange") ? "1c" : "csv";
      const importedItem = {
        op_id: `op-${operations.length + 1}`,
        organization_id: "acme",
        cash_account_id: body.cash_account_id || "main",
        op_date: "2026-10-19",
        amount_rub: 75000,
        category_group: body.default_category_group || "operating",
        category: "bank_statement",
        counterparty: "Банковская выписка",
        marketplace: "",
        account_id: "",
        source: "bank_import",
        external_ref: "bank_import:mock1",
        comment: "Импорт 1С",
      };
      operations.unshift(importedItem);
      return json(route, 200, {
        detected_format: detected,
        imported: 1,
        skipped_duplicates: 0,
        errors: [],
        items: [importedItem],
      });
    }
    if (path.endsWith("/cashflow/operations")) {
      if (method === "GET") {
        const inflows = operations.filter((o) => o.amount_rub > 0).reduce((s, o) => s + o.amount_rub, 0);
        const outflows = operations.filter((o) => o.amount_rub < 0).reduce((s, o) => s + Math.abs(o.amount_rub), 0);
        return json(route, 200, {
          items: operations,
          opening_cash_rub: 250000,
          total_inflows_rub: inflows,
          total_outflows_rub: outflows,
          net_cashflow_rub: inflows - outflows,
          closing_cash_rub: 250000 + inflows - outflows,
          reconciliation_ok: true,
          pagination: { total: operations.length, limit: 500, offset: 0 },
        });
      }
      const body = req.postDataJSON();
      const created = {
        ...body,
        op_id: `op-${operations.length + 1}`,
        organization_id: "acme",
        source: "manual",
        external_ref: "",
      };
      operations.unshift(created);
      return json(route, 201, created);
    }
    if (path.endsWith("/cashflow/planned")) {
      if (method === "GET") return json(route, 200, []);
      return json(route, 201, { planned_id: "pl-new", ...req.postDataJSON(), organization_id: "acme" });
    }
    if (path.endsWith("/cashflow/calendar")) {
      const horizon = Number(url.searchParams.get("horizon_days") || 30);
      return json(route, 200, makeCalendar(horizon));
    }
    if (path.endsWith("/cashflow/loans")) {
      return json(route, 200, {
        items: loans,
        summary: {
          active_count: loans.length,
          total_principal_rub: 440000,
          remaining_debt_rub: 420883.86,
          monthly_interest_pnl_rub: 6800,
          monthly_cashflow_dds_rub: 25916.14,
        },
      });
    }
    if (path.includes("/cashflow/loans/") && path.endsWith("/schedule")) {
      return json(route, 200, {
        instrument: loans[0],
        schedule: [
          {
            period_index: 1,
            due_date: "2026-11-01",
            opening_principal_rub: 200000,
            principal_payment_rub: 0,
            interest_payment_rub: 3000,
            total_payment_rub: 3000,
            closing_principal_rub: 200000,
          },
          {
            period_index: 12,
            due_date: "2027-10-01",
            opening_principal_rub: 200000,
            principal_payment_rub: 200000,
            interest_payment_rub: 3000,
            total_payment_rub: 203000,
            closing_principal_rub: 0,
          },
        ],
      });
    }
    if (path.endsWith("/cashflow/export.xlsx")) {
      return xlsxFulfill(route, "cashflow_2026-10-01_2026-10-20.xlsx");
    }

    // Balance endpoints
    if (path.endsWith("/balance/snapshot")) {
      return json(route, 200, snapshots[0]);
    }
    if (path.endsWith("/balance/history")) {
      return json(route, 200, { items: snapshots });
    }
    if (path.endsWith("/balance/export.xlsx")) {
      return xlsxFulfill(route, "balance_sheet_2026-10-20.xlsx");
    }
    if (path.endsWith("/balance")) {
      return json(
        route,
        200,
        makeBalanceSheet(
          url.searchParams.get("marketplace") || "all",
          url.searchParams.get("ebitda_multiplier"),
          url.searchParams.get("headcount"),
        ),
      );
    }

    return json(route, 200, { items: [] });
  });
}

async function signIn(page, hashRoute) {
  await page.goto(hashRoute);
  await page.evaluate((key) => sessionStorage.setItem("bormostats_api_key", key), USER_KEY);
  await page.reload();
}

test("Owner flows: Cashflow, Balance, Stocks Batches & multi-sheet XLSX across wb/ozon/ym/all", async ({ page }) => {
  const pageErrors = [];
  const consoleErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });

  await setupWave3Mocks(page, { role: "owner" });
  await signIn(page, "#/cashflow");

  // 1. Cashflow Monthly DDS + Payout Sync (including WB no_direct_payout_feed note) + XLSX export
  await expect(page.locator("nav")).toContainText("ДДС и платежи");
  await expect(page.locator("nav")).toContainText("Баланс");
  await expect(page.locator("main")).toContainText("Сверка ДДС: сходится");
  await expect(page.locator("main")).toContainText("Яндекс Маркет");
  await expect(page.locator("main")).not.toContainText("СПП WB");

  await page.getByRole("button", { name: "Синхронизация выплат" }).click();
  await expect(page.locator('[data-tour="sync-payouts-result"]')).toContainText("Без прямой ленты выплат");

  const [cfDownload] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Экспорт XLSX" }).click(),
  ]);
  expect(cfDownload.suggestedFilename()).toContain("cashflow_");

  // Switch marketplace filter across WB, Ozon, YM, All
  for (const label of [/^WB/, "Ozon", "Яндекс Маркет", "Все площадки"]) {
    await page.locator('[data-tour="account"]').getByRole("button").first().click();
    await page.locator('[data-tour="account"]').getByRole("button", { name: label }).click();
    await expect(page.locator("main")).toContainText("Сверка ДДС: сходится");
  }

  // 2. Cashflow Ledger + Statement Import (1C auto-detect)
  await page.getByRole("tab", { name: "Журнал операций" }).click();
  await expect(page.locator("main")).toContainText("ООО Поставщик");
  await page.getByRole("button", { name: "Импорт выписки" }).click();
  await page.getByLabel("Вставьте текст выписки (CSV или 1С)").fill("1CClientBankExchange\nСекцияДокумент=Платежное поручение");
  await page.getByRole("button", { name: "Импортировать текст" }).click();
  await expect(page.locator("main")).toContainText("Импортировано (1c): 1");

  // 3. Payment Calendar 30/60/90d + Cash-Gap Alert
  await page.getByRole("tab", { name: "Платёжный календарь" }).click();
  await expect(page.locator('[data-tour="cash-gap-alert"]')).toContainText("Обнаружен прогнозный кассовый разрыв!");
  const horizonGroup = page.getByRole("group", { name: "Горизонт прогноза" });
  await horizonGroup.getByRole("button", { name: "60 дней" }).click();
  await expect(page.locator('[data-tour="cash-gap-alert"]')).toContainText("48 000");
  await horizonGroup.getByRole("button", { name: "90 дней" }).click();

  // 4. Loans (bullet_end / annuity / differentiated) + P&L vs DDS split + Schedule
  await page.getByRole("tab", { name: "Займы и инвестиции" }).click();
  await expect(page.locator("main")).toContainText("Тело в конце срока");
  await expect(page.locator("main")).toContainText("Аннуитетный");
  await expect(page.locator("main")).toContainText("Дифференцированный");
  await expect(page.locator("main")).toContainText("проценты по займам относятся на расходы в P&L");
  await page.locator("tbody").getByRole("button", { name: "График" }).first().click();
  await expect(page.locator("main")).toContainText("График платежей");

  // 5. Management Balance Sheet across wb, ozon, ym, all + snapshot + XLSX export
  await page.goto("#/balance");
  await expect(page.locator("main")).toContainText("Собственный капитал");
  await expect(page.locator("main")).toContainText("Капитализация бизнеса");
  await expect(page.locator("main")).toContainText("Дебиторка площадок по кабинетам");
  await expect(page.locator("main")).toContainText("Не применимо");
  await expect(page.locator('[data-tour="balance-reconciliation"]')).toContainText("Сверка P&L ↔ ДДС ↔ Баланс");

  await page.getByRole("button", { name: "Сохранить снимок" }).click();
  await expect(page.locator("main")).toContainText("Снимок баланса сохранён");

  const [balDownload] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Экспорт XLSX" }).click(),
  ]);
  expect(balDownload.suggestedFilename()).toContain("balance_sheet_");

  // 6. Stocks: Остатки + Партии и Landed Cost tab (flat/fifo/weighted_avg + BormoSklad sync + XLSX)
  await page.goto("#/stocks");
  await expect(page.locator("main")).toContainText("Термокружка стальная");
  await page.getByRole("tab", { name: "Партии и Landed Cost" }).click();
  await expect(page.locator("main")).toContainText("ART-101");

  await page.getByLabel("Метод списания себестоимости").selectOption("fifo");
  await expect(page.locator("main")).toContainText("FIFO");
  await page.getByLabel("Метод списания себестоимости").selectOption("weighted_avg");
  await expect(page.locator("main")).toContainText("Средневзвешенная");

  await page.getByRole("button", { name: /Синхр\. с BormoSklad/ }).click();
  await expect(page.locator("main")).toContainText("Синхронизация с BormoSklad: 3 партий");

  const [supDownload] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Экспорт XLSX" }).click(),
  ]);
  expect(supDownload.suggestedFilename()).toContain("supply_batches");

  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});

test("RBAC enforcement: Manager and Viewer cannot see Cashflow/Balance nav or call forbidden APIs, Viewer hides Stocks Batches tab", async ({ page }) => {
  const forbiddenCalls = [];
  const pageErrors = [];
  const consoleErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });

  // 1. Manager check
  await setupWave3Mocks(page, {
    role: "manager",
    onApiCall: ({ path }) => {
      if (path.includes("/cashflow") || path.includes("/balance")) {
        forbiddenCalls.push(`manager:${path}`);
      }
    },
  });
  await signIn(page, "#/stocks");

  await expect(page.locator("nav")).not.toContainText("ДДС и платежи");
  await expect(page.locator("nav")).not.toContainText("Баланс");

  // Manager sees Batches tab read-only
  await expect(page.getByRole("tab", { name: "Партии и Landed Cost" })).toBeVisible();
  await page.getByRole("tab", { name: "Партии и Landed Cost" }).click();
  await expect(page.locator("main")).toContainText("Режим просмотра");
  await expect(page.getByRole("button", { name: "Добавить партию" })).toHaveCount(0);

  // Direct navigation to /cashflow and /balance shows restricted access with zero API calls
  await page.goto("#/cashflow");
  await expect(page.locator('[data-tour="restricted-access"]')).toContainText("Доступ ограничен");
  await page.goto("#/balance");
  await expect(page.locator('[data-tour="restricted-access"]')).toContainText("Доступ ограничен");
  expect(forbiddenCalls).toEqual([]);

  // 2. Viewer check
  const viewerForbiddenCalls = [];
  await page.unroute("**/api/v1/**");
  await setupWave3Mocks(page, {
    role: "viewer",
    onApiCall: ({ path }) => {
      if (path.includes("/cashflow") || path.includes("/balance") || path.includes("/supplies")) {
        viewerForbiddenCalls.push(`viewer:${path}`);
      }
    },
  });
  await signIn(page, "#/stocks");
  await expect(page.locator("nav")).not.toContainText("ДДС и платежи");
  await expect(page.locator("nav")).not.toContainText("Баланс");
  await expect(page.getByRole("tab", { name: "Партии и Landed Cost" })).toHaveCount(0);

  await page.goto("#/cashflow");
  await expect(page.locator('[data-tour="restricted-access"]')).toContainText("Доступ ограничен");
  await page.goto("#/balance");
  await expect(page.locator('[data-tour="restricted-access"]')).toContainText("Доступ ограничен");

  expect(viewerForbiddenCalls).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
