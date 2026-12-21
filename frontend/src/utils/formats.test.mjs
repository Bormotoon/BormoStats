import test from "node:test";
import assert from "node:assert/strict";
import {
  isSafeImageUrl,
  buyerCardUrl,
  percentFmt,
  ratioOrNull,
  nullableMoneyFmt,
  nullableNumberFmt,
  formatCell,
} from "./formats.js";

test("isSafeImageUrl permits https, http, and data:image URLs", () => {
  assert.equal(isSafeImageUrl("https://basket-01.wbbasket.ru/vol1/part1/123.jpg"), true);
  assert.equal(isSafeImageUrl("http://cdn.example.com/img.png"), true);
  assert.equal(isSafeImageUrl("data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="), true);
});

test("isSafeImageUrl rejects javascript:, data:text/html, and malformed inputs", () => {
  assert.equal(isSafeImageUrl("javascript:alert(1)"), false);
  assert.equal(isSafeImageUrl("data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg=="), false);
  assert.equal(isSafeImageUrl("ftp://example.com/img.jpg"), false);
  assert.equal(isSafeImageUrl(""), false);
  assert.equal(isSafeImageUrl(null), false);
  assert.equal(isSafeImageUrl(undefined), false);
  assert.equal(isSafeImageUrl(12345), false);
});

test("buyerCardUrl validates IDs and encodes parameters", () => {
  assert.equal(buyerCardUrl("wb", "123456"), "https://www.wildberries.ru/catalog/123456/detail.aspx");
  assert.equal(buyerCardUrl("wb", "invalid_id"), null);
  assert.equal(buyerCardUrl("ozon", "987654"), "https://www.ozon.ru/product/987654/");
  assert.equal(buyerCardUrl("ozon", "bad_sku"), null);
  assert.equal(buyerCardUrl("ym", "SKU-100"), "https://market.yandex.ru/search?text=SKU-100");
});


test("percentFmt returns em-dash for null, undefined, empty, and NaN", () => {
  assert.equal(percentFmt(null), "—");
  assert.equal(percentFmt(undefined), "—");
  assert.equal(percentFmt(""), "—");
  assert.equal(percentFmt(Number.NaN), "—");
  assert.equal(percentFmt(Infinity), "—");
  assert.match(percentFmt(0.1234), /12[.,]34%/);
});

test("ratioOrNull returns null when denominator is zero", () => {
  assert.equal(ratioOrNull([], "clicks", "shows"), null);
  assert.equal(ratioOrNull([{ clicks: 5, shows: 0 }], "clicks", "shows"), null);
  assert.equal(ratioOrNull([{ clicks: 2, shows: 10 }, { clicks: 3, shows: 15 }], "clicks", "shows"), 0.2);
});

test("nullableMoneyFmt and nullableNumberFmt return em-dash for nullish or non-finite values", () => {
  assert.equal(nullableMoneyFmt(null), "—");
  assert.equal(nullableMoneyFmt(undefined), "—");
  assert.equal(nullableMoneyFmt(""), "—");
  assert.equal(nullableMoneyFmt(Number.NaN), "—");
  assert.equal(nullableMoneyFmt(Infinity), "—");
  assert.match(nullableMoneyFmt(1234.5), /1\s?234,5/);

  assert.equal(nullableNumberFmt(null), "—");
  assert.equal(nullableNumberFmt(undefined), "—");
  assert.equal(nullableNumberFmt(Number.NaN), "—");
  assert.equal(nullableNumberFmt(42.567, 2), "42,57");
});

test("formatCell returns em-dash for null, undefined, and empty string", () => {
  assert.equal(formatCell("clicks", null), "—");
  assert.equal(formatCell("clicks", undefined), "—");
  assert.equal(formatCell("clicks", ""), "—");
});
