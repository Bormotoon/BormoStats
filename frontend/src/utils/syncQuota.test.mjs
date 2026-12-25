import test from "node:test";
import assert from "node:assert/strict";
import { quotaView } from "./syncQuota.mjs";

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
