import { type PointerEvent, useState } from "react";
import type { Chart } from "./pickChart";

const format = (value: number | null) =>
  value === null ? "–" : value.toLocaleString(undefined, { maximumFractionDigits: 2 });
const color = (index: number, count: number) => (count === 1 ? "var(--accent)" : `var(--series-${index + 1})`);

export function ChartView({ chart }: { chart: Chart }) {
  const Plot = { line: Lines, pie: Pie, bar: Bars }[chart.kind];
  return (
    <figure className="chart">
      <figcaption>{chart.title}</figcaption>
      <Plot chart={chart} />
    </figure>
  );
}

function Bars({ chart: { labels, series } }: { chart: Chart }) {
  const values = series[0]!.values;
  const known = values.filter((value) => value !== null);
  const low = Math.min(0, ...known);
  const span = Math.max(0, ...known) - low || 1;
  return (
    <div className="bars">
      {labels.map((label, i) => {
        const value = values[i]!;
        return (
          <div key={i} className="bar">
            <span className="name">{label}</span>
            <span>
              {value !== null && value !== 0 && (
                <i
                  style={{
                    marginLeft: `${((Math.min(value, 0) - low) / span) * 100}%`,
                    width: `${(Math.abs(value) / span) * 100}%`,
                    borderRadius: value < 0 ? "4px 0 0 4px" : "0 4px 4px 0",
                  }}
                />
              )}
            </span>
            <span className="number">{format(value)}</span>
          </div>
        );
      })}
    </div>
  );
}

function Pie({ chart: { title, labels, series } }: { chart: Chart }) {
  const values = series[0]!.values as number[];
  const total = values.reduce((sum, value) => sum + value, 0);
  let before = 0;
  const point = (share: number) => {
    const angle = share * 2 * Math.PI;
    return `${50 + 49 * Math.sin(angle)} ${50 - 49 * Math.cos(angle)}`;
  };
  const slices = values.map((value) => {
    const start = before / total;
    before += value;
    const large = value / total > 0.5 ? 1 : 0;
    return `M50 50L${point(start)}A49 49 0 ${large} 1 ${point(before / total)}Z`;
  });
  return (
    <div className="pie">
      <svg viewBox="0 0 100 100" role="img" aria-label={`Pie chart: ${title}`}>
        {slices.map((path, i) => (
          <path key={i} d={path} fill={color(i, values.length)} />
        ))}
      </svg>
      <div className="legend">
        {labels.map((label, i) => (
          <div key={i} className="part">
            <i style={{ background: color(i, values.length) }} />
            <span className="name">{label}</span>
            <span className="number">{format(values[i]!)}</span>
            <span className="number share">{Math.round((values[i]! / total) * 100)}%</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function Lines({ chart: { title, labels, series } }: { chart: Chart }) {
  const [active, setActive] = useState<number | null>(null);
  const known = series.flatMap((line) => line.values).filter((value) => value !== null);
  const ticks = axis(Math.min(0, ...known), Math.max(0, ...known));
  const low = ticks[0]!;
  const high = ticks.at(-1)!;
  const y = (value: number) => 100 - ((value - low) / (high - low)) * 100;
  const xs = positions(labels);

  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    const at = ((event.clientX - box.left) / box.width) * 100;
    setActive(xs.reduce((best, x, i) => (Math.abs(x - at) < Math.abs(xs[best]! - at) ? i : best), 0));
  }

  // Labels need about a quarter of the width each, also on a phone.
  const last = xs.length - 1;
  const named = xs.reduce<number[]>((kept, x, i) => {
    const hasRoom = x - xs[kept.at(-1)!]! >= 24 && 100 - x >= 24;
    return hasRoom ? [...kept, i] : kept;
  }, [0]);
  named.push(last);
  return (
    <>
      {series.length > 1 && (
        <div className="keys">
          {series.map((line, s) => (
            <span key={s}>
              <i style={{ background: color(s, series.length) }} />
              {line.name}
            </span>
          ))}
        </div>
      )}
      <div className="lines">
        <div className="scale">
          {ticks.map((tick) => (
            <span key={tick} style={{ top: `${y(tick)}%` }}>
              {tick.toLocaleString(undefined, high >= 10000 ? { notation: "compact" } : { maximumFractionDigits: 4 })}
            </span>
          ))}
          {/* Gives the scale the width of its longest number. */}
          <b>{ticks.map((tick) => tick.toLocaleString(undefined, high >= 10000 ? { notation: "compact" } : {})).reduce((a, b) => (b.length > a.length ? b : a))}</b>
        </div>
        <div className="plot" onPointerMove={onPointerMove} onPointerLeave={() => setActive(null)}>
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label={`Line chart: ${title}`}>
            {ticks.map((tick) => (
              <path key={tick} className={tick === 0 ? "base" : "grid"} d={`M0 ${y(tick)}H100`} />
            ))}
            {active !== null && <path className="base" d={`M${xs[active]} 0V100`} />}
            {series.map((line, s) => (
              <polyline
                key={s}
                stroke={color(s, series.length)}
                points={line.values.flatMap((value, i) => (value === null ? [] : [`${xs[i]},${y(value)}`])).join(" ")}
              />
            ))}
          </svg>
          {series.map((line, s) => {
            const i = active ?? line.values.findLastIndex((value) => value !== null);
            const value = line.values[i];
            if (value === null || value === undefined) return null;
            return <i key={s} style={{ left: `${xs[i]}%`, top: `${y(value)}%`, background: color(s, series.length) }} />;
          })}
          {active !== null && (
            <div
              className="tip"
              style={{
                left: `${xs[active]}%`,
                transform: xs[active]! < 50 ? "translateX(12px)" : "translateX(calc(-100% - 12px))",
              }}
            >
              {series.map((line, s) => (
                <div key={s}>
                  <span style={{ background: color(s, series.length) }} />
                  <strong>{format(line.values[active]!)}</strong> {line.name}
                </div>
              ))}
              {labels[active]}
            </div>
          )}
        </div>
        <div className="moments">
          {named.map((i) => (
            <span key={i} style={{ left: `${xs[i]}%`, transform: `translateX(-${xs[i]}%)` }}>
              {labels[i]}
            </span>
          ))}
        </div>
      </div>
    </>
  );
}

/** Places dates by their real distance, so that a gap in the data stays visible. */
function positions(labels: string[]): number[] {
  const isDate = labels.every((label) => /^\d{4}(-\d\d(-\d\d.*)?)?$/.test(label));
  let values = labels.map((label, i) => (isDate ? Date.parse(label) : i));
  if (values.some(Number.isNaN)) values = labels.map((_, i) => i);
  const first = values[0]!;
  const length = values.at(-1)! - first;
  return values.map((value) => ((value - first) / length) * 100);
}

/** Round numbers from at most `low` to at least `high`. */
function axis(low: number, high: number): number[] {
  const rough = (high - low || 1) / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].find((factor) => factor * power >= rough)! * power;
  const from = Math.floor(low / step);
  const to = Math.max(Math.ceil(high / step), from + 1);
  return Array.from({ length: to - from + 1 }, (_, i) => Number(((from + i) * step).toPrecision(12)));
}
