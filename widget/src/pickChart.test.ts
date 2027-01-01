import assert from "node:assert/strict";
import { test } from "node:test";
import { pickChart } from "./pickChart.ts";

const pick = (columns: string[], rows: unknown[][], more = {}) =>
  pickChart({ database: "shop", query: "SELECT 1", columns, rows, ...more });
const kind = (...args: Parameters<typeof pick>) => pick(...args)?.kind ?? null;
const many = (count: number) => Array.from({ length: count }, (_, i) => [`Product ${i}`, i + 1]);

test("dates become a line, in order of time", () => {
  const chart = pick(["month", "orders"], [["2025-03", 7], ["2025-01", 5], ["2025-02", 6]]);
  assert.deepEqual(chart, {
    kind: "line",
    title: "Orders by month",
    labels: ["2025-01", "2025-02", "2025-03"],
    series: [{ name: "orders", values: [5, 6, 7] }],
  });
});

test("year and month numbers are one moment", () => {
  const chart = pick(["OrderYear", "OrderMonth", "Total"], [[2024, 12, 5], [2025, 1, 6]]);
  assert.deepEqual(chart?.labels, ["2024-12", "2025-01"]);
  assert.deepEqual(chart?.series, [{ name: "total", values: [5, 6] }]);
});

test("the first days of months are shown as months", () => {
  const chart = pick(["month", "n"], [["2025-01-01T00:00:00+00:00", 1], ["2025-02-01T00:00:00+00:00", 2]]);
  assert.deepEqual(chart?.labels, ["2025-01", "2025-02"]);
});

test("month names keep the order of the result", () => {
  assert.deepEqual(pick(["month", "n"], [["January", 1], ["February", 2]])?.labels, ["January", "February"]);
});

test("a category next to dates gives one line each, with gaps where a date is missing", () => {
  const rows = [["2025-01", "A", 1], ["2025-02", "A", 2], ["2025-02", "B", 3], ["2025-03", "B", 4]];
  const chart = pick(["month", "category", "sales"], rows);
  assert.equal(chart?.kind, "line");
  assert.deepEqual(chart?.series, [
    { name: "A", values: [1, 2, null] },
    { name: "B", values: [null, 3, 4] },
  ]);
});

test("up to 5 parts of a whole become a pie, more become bars", () => {
  assert.equal(kind(["category", "revenue"], many(5)), "pie");
  assert.equal(kind(["category", "revenue"], many(6)), "bar");
  assert.equal(kind(["category", "revenue"], many(26)), null);
});

test("values that are not parts of a whole never become a pie", () => {
  const rows = many(4);
  assert.equal(kind(["category", "avg_price"], rows), "bar");
  assert.equal(kind(["category", "salary"], rows, { query: "SELECT c, AVG(salary) AS salary" }), "bar");
  assert.equal(kind(["category", "change"], [["A", 5], ["B", -2]]), "bar");
  assert.equal(kind(["category", "sales"], [["A", 5], ["B", null]]), "bar");
});

test("a top list is not a whole", () => {
  for (const query of ["… ORDER BY 2 DESC LIMIT 4", "SELECT TOP 4 name", "SELECT TOP (4) name", '[{"$limit": 4}]']) {
    assert.equal(kind(["name", "orders"], many(4), { query }), "bar", query);
  }
  assert.equal(kind(["name", "orders"], many(4), { query: "… LIMIT 1000" }), "pie");
});

test("ids are not values", () => {
  const chart = pick(["customer_id", "name", "ticket_count"], [[10, "Ann", 16], [37, "Bob", 11]]);
  assert.deepEqual(chart?.labels, ["Ann", "Bob"]);
  assert.deepEqual(chart?.series[0]?.values, [16, 11]);
  assert.equal(kind(["id", "name"], [[1, "Ann"], [2, "Bob"]]), null);
});

test("a count per month is a value, not a date", () => {
  assert.equal(pick(["agent", "tickets_per_month"], [["Ann", 3], ["Bob", 4]])?.kind, "pie");
});

test("single records are not a development over time", () => {
  const rows = [["Ann", "2025-01-05", 9], ["Bob", "2025-01-07", 8]];
  assert.equal(pick(["name", "order_date", "total"], rows)?.kind, "pie");
  assert.equal(kind(["order_date", "total"], [["2025-01-05", 9], ["2025-01-05", 8]]), null);
});

test("equal names are told apart by the next column, or not drawn", () => {
  const chart = pick(["category", "country", "n"], [["A", "India", 1], ["A", "Japan", 2]]);
  assert.deepEqual(chart?.labels, ["A · India", "A · Japan"]);
  assert.equal(kind(["name", "n"], [["A", 1], ["A", 2]]), null);
});

test("no chart without rows, for one row, for text or for an incomplete result", () => {
  assert.equal(pickChart({ database: "shop", query: "" }), null);
  assert.equal(kind(["n"], [[5]]), null);
  assert.equal(kind(["n"], [[5], [6]]), null);
  assert.equal(kind(["name", "city"], [["A", "X"], ["B", "Y"]]), null);
  assert.equal(kind(["category", "n"], many(3), { truncated: true }), null);
});
