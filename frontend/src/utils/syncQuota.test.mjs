import test from "node:test";
import assert from "node:assert/strict";
import { quotaView } from "./syncQuota.mjs";

const free = { interval_seconds: 120, server_now: "2026-12-24T11:00:00Z", next_allowed_at: null, reason: null, queue_size: 0 };
const busy = { ...free, reason: "quota_wait", next_allowed_at: "2026-12-24T11:01:24Z", queue_size: 3 };

test("Свободный интервал отличим от непроверенного и занятого очередью", () => {
  assert.equal(quotaView(free, 0).text, "Доступно");
  assert.equal(quotaView({ ...free, queue_size: 3 }, 0).text, "В очереди 3");
  assert.equal(quotaView({ ...free, queue_size: null }, 0).text, "Нет данных");
  assert.equal(quotaView(undefined, 0).limit, "—");
  assert.equal(quotaView(undefined, 0).text, "Нет данных");
});

test("До ответа сервера истечение таймера не подтверждает доступность", () => {
  assert.equal(quotaView(busy, 0).limit, "1 / 120 сек.");
  assert.equal(quotaView(busy, 0).text, "01:24 · в очереди 3");
  assert.equal(quotaView(busy, 83999).text, "00:01 · в очереди 3");
  assert.equal(quotaView(busy, 84000).text, "Нет данных");
});

test("Ограничение 420 с переходом через полночь в часовом поясе интерфейса", () => {
  const limited = { ...busy, reason: "rate_limited", interval_seconds: 60,
    server_now: new Date(2026, 11, 24, 23, 59).toISOString(),
    next_allowed_at: new Date(2026, 11, 25, 0, 1).toISOString() };
  assert.equal(quotaView(limited, 0).limit, "1 / 60 сек.");
  assert.match(quotaView(limited, 0).text, /^Ограничение до 25\.12.*00:01 · в очереди 3$/);
});


test("Ожидание заканчивается повторной проверкой на сервере", () => {
  const q = { interval_seconds: 120, wait_seconds: 84 };
  assert.equal(quotaView(q, 0).limit, "1 / 120 сек.");
  assert.equal(quotaView(q, 0).text, "Доступно через 01:24");
  assert.equal(quotaView(q, 83999).text, "Доступно через 00:01");
  assert.equal(quotaView(q, 84000).text, "Нет данных");
  assert.equal(quotaView({ ...q, wait_seconds: 0 }, 0).text, "Доступно");
});

test("Неизвестный остаток не означает доступность", () => {
  assert.equal(quotaView(null, 0).limit, "—");
  for (const wait_seconds of [null, undefined, -1, NaN, "0"]) {
    const view = quotaView({ interval_seconds: 60, wait_seconds }, 0);
    assert.equal(view.limit, "1 / 60 сек.");
    assert.equal(view.text, "Нет данных");
  }
});
