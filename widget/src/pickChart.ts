import type { Result } from "./api";

export type Series = { name: string; values: (number | null)[] };
export type Chart = { kind: "line" | "pie" | "bar"; title: string; labels: string[]; series: Series[] };

const MAX_SLICES = 5;
const MAX_LINES = 5;
const MAX_BARS = 25;

// Time units that databases return as plain numbers, with the values they can have. Largest first.
const UNITS: Record<string, [from: number, to: number, prefix: string]> = {
  year: [1900, 2100, ""],
  quarter: [1, 4, "Q"],
  month: [1, 12, ""],
  week: [1, 53, "W"],
  day: [1, 31, ""],
};
const ISO_DATE = /^\d{4}-\d\d(-\d\d([T ].*)?)?$/;
const SORTABLE = /^(\d{4}(-([QW]?\d+)(-.*)?)?|[QW]?\d\d?)$/;
// The sum of such values means nothing, so they are not shares of a whole.
const NOT_A_SHARE = ["avg", "average", "mean", "median", "min", "max", "price", "rate", "ratio", "percent", "percentage", "pct"];

const words = (name: string) =>
  name
    .replace(/([a-z\d])([A-Z])/g, "$1 $2")
    .toLowerCase()
    .split(/[^\p{L}\p{N}]+/u)
    .filter(Boolean);
const phrase = (name: string) => words(name).join(" ");
const unit = (name: string) => words(name).at(-1) ?? "";
const unique = (values: string[]) => new Set(values).size === values.length;

/**
 * Picks a chart for a result, or null if a table says it better. Dates become a line, a whole with
 * few parts a pie, and other categories bars.
 */
export function pickChart({ columns, rows, query, truncated }: Result): Chart | null {
  // A chart of an incomplete result would look like the full picture.
  if (!columns || !rows || rows.length < 2 || truncated) return null;

  const times: number[] = [];
  const categories: number[] = [];
  const ids: number[] = [];
  const measures: number[] = [];
  columns.forEach((name, c) => {
    const values = rows.map((row) => row[c]);
    const known = values.filter((value) => value !== null && value !== undefined);
    if (!known.length || known.some((value) => typeof value === "object")) return;
    const complete = known.length === values.length;
    if (!known.every((value) => typeof value === "number")) {
      const isDate = known.every((value) => ISO_DATE.test(String(value)));
      if (isDate || unit(name) in UNITS || unit(name) === "date") {
        if (complete) times.push(c);
      } else categories.push(c);
    } else if (unit(name) === "id") ids.push(c);
    else if (complete && isTimeUnit(name, known as number[])) times.push(c);
    else measures.push(c);
  });
  const measure = measures[0];
  if (measure === undefined) return null;
  const numbers = rows.map((row) => (row[measure] ?? null) as number | null);
  const text = (c: number) => rows.map((row) => String(row[c] ?? "–"));
  const title = (by: string) => {
    const name = phrase(columns[measure]!);
    return `${name.charAt(0).toUpperCase()}${name.slice(1)} by ${by}`;
  };

  const groupColumns = categories.length ? categories : ids;
  const names = groupColumns.length ? text(groupColumns[0]!) : [];
  const groups = [...new Set(names)];

  if (times.length) {
    const moments = timeLabels(columns, rows, times);
    let labels = [...new Set(moments)];
    if (labels.every((label) => SORTABLE.test(label))) labels = labels.sort();
    const lines = (groups.length ? groups : [phrase(columns[measure]!)]).map((name) => {
      const points = new Map<string, number | null>();
      let count = 0;
      moments.forEach((moment, r) => {
        if (groups.length && names[r] !== name) return;
        points.set(moment, numbers[r]!);
        count++;
      });
      return { name, count, points };
    });
    // Two values for one moment: the rows are single records, not a development over time.
    if (lines.length <= MAX_LINES && lines.every(({ count, points }) => count > 1 && count === points.size)) {
      const series = lines.map(({ name, points }) => ({
        name,
        values: labels.map((label) => points.get(label) ?? null),
      }));
      return { kind: "line", title: title(phrase(columns[times[0]!]!)), labels, series };
    }
  }

  if (!groupColumns.length || rows.length > MAX_BARS) return null;
  let labels = names;
  if (!unique(labels)) {
    const parts = groupColumns.map(text);
    labels = rows.map((_, r) => parts.map((part) => part[r]).join(" · "));
    if (!unique(labels)) return null;
  }
  const isShare =
    rows.length <= MAX_SLICES &&
    numbers.every((value) => value !== null && value > 0) &&
    !words(columns[measure]!).some((word) => NOT_A_SHARE.includes(word)) &&
    !/\bavg\s*\(|"\$avg"/i.test(query) &&
    !isTopList(query, rows.length);
  return {
    kind: isShare ? "pie" : "bar",
    title: title(phrase(columns[groupColumns[0]!]!)),
    labels,
    series: [{ name: phrase(columns[measure]!), values: numbers }],
  };
}

/** Tells a month number from a count such as `tickets_per_month`. */
function isTimeUnit(name: string, values: number[]) {
  const range = UNITS[unit(name)];
  if (!range || words(name).some((word) => word === "per" || NOT_A_SHARE.includes(word))) return false;
  return values.every((value) => Number.isInteger(value) && value >= range[0] && value <= range[1]);
}

function timeLabels(columns: string[], rows: unknown[][], times: number[]): string[] {
  const dates = times.find((c) => rows.every((row) => ISO_DATE.test(String(row[c]))));
  if (dates !== undefined) {
    let labels = rows.map((row) => String(row[dates]));
    if (labels.every((label) => /[T ]00:00(:00)?(\.0+)?(Z|[+-]\d\d:?\d\d)?$/.test(label))) {
      labels = labels.map((label) => label.slice(0, 10));
    }
    const isMonths = labels.every((label) => /^\d{4}-\d\d-01$/.test(label));
    return isMonths ? labels.map((label) => label.slice(0, 7)) : labels;
  }
  const order = Object.keys(UNITS);
  const sorted = [...times].sort((a, b) => order.indexOf(unit(columns[a]!)) - order.indexOf(unit(columns[b]!)));
  return rows.map((row) =>
    sorted
      .map((c) => {
        const value = row[c];
        return typeof value === "number"
          ? UNITS[unit(columns[c]!)]![2] + String(value).padStart(unit(columns[c]!) === "quarter" ? 1 : 2, "0")
          : String(value);
      })
      .join("-"),
  );
}

/** The 5 best of many are not a whole, so they must not look like one. */
function isTopList(query: string, count: number) {
  const limits = query.matchAll(/(?:\blimit|"\$limit"|\btop|\bfetch\s+(?:first|next))\W*(\d+)/gi);
  return [...limits].some((match) => Number(match[1]) === count);
}
