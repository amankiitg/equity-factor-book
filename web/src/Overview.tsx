// The PM-first overview: the answer to "how is the book doing" in one screen.
//
// The page used to open on the book monitor, which is the right page for someone
// checking the loop and the wrong one for someone checking the book. This tab is
// the second reader: the strategy in one sentence, the four numbers that say how
// it is going, a banner that only appears when something needs a person, and three
// pictures that show the shape of the P&L and the risk. Everything diagnostic stays
// behind the other tabs.
//
// The charts are drawn by hand in SVG. The page has no chart library, and three
// small plots do not justify one. Colour always carries a second cue: a legend
// entry, a sign, or a written label, so the picture is not the only place a number
// is stated.

import { useLayoutEffect, useRef, useState } from "react";

import { pnlSince } from "./since";
import { holdingsRows } from "./conversions";
import type { Exceptions } from "./exceptions";
import { dollars, percent, pnlClass, signedDollars } from "./format";
import { InfoIcon } from "./Panel";
import { sectorLabel } from "./sectors";
import type { Reconciliation, RunState, Tone } from "./status";
import { freshness, ageText } from "./status";
import { etDateTime } from "./format";
import { legReasonWord } from "./labels";
import type { AttributionDay, MonthlyBlock, Snapshot } from "./types";

/** A short explanation behind the (i) beside a title. */
export function Info({ title, children }: { title: string; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <span className="relative inline-block align-middle" data-how-to-read="true">
      <button
        type="button"
        aria-label={`about ${title}`}
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        className="ml-1.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-slate-500 hover:bg-slate-200 focus:outline-none focus-visible:ring-2 focus-visible:ring-slate-400"
      >
        <InfoIcon />
      </button>
      {open ? (
        <span
          role="dialog"
          aria-label={`about ${title}`}
          data-info={title}
          className="absolute left-0 top-5 z-20 w-72 rounded border border-slate-300 bg-white p-2 text-xs font-normal normal-case tracking-normal leading-snug text-slate-700 shadow-lg"
        >
          {children}
        </span>
      ) : null}
    </span>
  );
}

function Title({
  title,
  info,
  plain = false,
}: {
  title: string;
  info: React.ReactNode;
  /** Say the title in the case it is written in: a date reads as a date. */
  plain?: boolean;
}) {
  return (
    <p
      className={`flex items-center gap-1.5 text-xs font-semibold ${
        plain ? "text-slate-600" : "uppercase tracking-wide text-slate-500"
      }`}
    >
      {title}
      <Info title={title}>{info}</Info>
    </p>
  );
}

/** A KPI card: one number, its unit, and the sentence that makes it readable. */
function Kpi({
  title,
  value,
  valueClass,
  detail,
  info,
  children,
  hook,
  plainTitle = false,
}: {
  title: string;
  value?: React.ReactNode;
  valueClass?: string;
  detail?: React.ReactNode;
  info: React.ReactNode;
  children?: React.ReactNode;
  hook: string;
  plainTitle?: boolean;
}) {
  return (
    <section
      data-kpi={hook}
      className="min-w-0 rounded border border-slate-200 bg-white px-3 py-2"
    >
      <Title title={title} info={info} plain={plainTitle} />
      {value === undefined ? null : (
        <p className={`efb-stat mt-2 ${valueClass ?? "text-slate-900"}`}>
          {value}
        </p>
      )}
      {detail === undefined ? null : (
        <p className="text-xs text-slate-500">{detail}</p>
      )}
      {children}
    </section>
  );
}

const bps = (value: number | null | undefined, places = 1): string => {
  if (value === null || value === undefined) return "n/a";
  const shown = (value * 1e4).toFixed(places);
  return `${Number(shown) >= 0 ? "+" : ""}${shown} bp`;
};

const dayShort = (value: string | null | undefined): string => {
  if (!value) return "-";
  return value.slice(5, 10);
};

/** The last attributed session, by its own date rather than by array order. */
export function lastDay(snapshot: Snapshot): AttributionDay | null {
  const rows = snapshot.attribution?.live?.daily ?? [];
  if (!rows.length) return null;
  return [...rows].sort((a, b) =>
    String(a.trade_date ?? "").localeCompare(String(b.trade_date ?? "")),
  )[rows.length - 1];
}

/**
 * The rate the cash reference line is drawn at, a year.
 *
 * The page has no deposit or funding feed, so this is a stated assumption rather
 * than a measured rate: one number, printed in the legend beside the line, so a
 * reader can see what the comparison is. Change it here and the line, its legend
 * and its end label move together.
 */
export const CASH_ANNUAL_RATE = 0.04;

/** Sessions the cash line accrues over: the calendar the book trades. */
const SESSIONS_PER_YEAR = 252;

/**
 * How far the S&P 500 is scaled so its swings are the book's, over the live sessions.
 *
 * The S&P's daily standard deviation and the book's own, both measured over every
 * daily row the attribution wrote since go-live, and their ratio: the book runs at
 * roughly a tenth of the index's volatility, so an unscaled index line dwarfs it.
 * One factor for the whole page - the go-live panel and the since panels are drawn
 * to the same ruler, and the legend prints the number it used.
 */
export function spyVolScale(snapshot: Snapshot): number {
  const pairs: Array<[number, number]> = [];
  for (const row of snapshot.attribution?.live?.daily ?? []) {
    const book = row.pnl_total;
    const market = row.market_return;
    if (
      typeof book === "number" &&
      typeof market === "number" &&
      Number.isFinite(book) &&
      Number.isFinite(market)
    ) {
      pairs.push([book, market]);
    }
  }
  const sd = (values: number[]): number => {
    if (values.length < 2) return 0;
    const mean = values.reduce((sum, value) => sum + value, 0) / values.length;
    const variance =
      values.reduce((sum, value) => sum + (value - mean) ** 2, 0) / (values.length - 1);
    return Math.sqrt(variance);
  };
  const market = sd(pairs.map((pair) => pair[1]));
  if (!(market > 0)) return 1;
  return sd(pairs.map((pair) => pair[0])) / market;
}

interface CumulativePoint {
  date: string;
  total: number;
  factor: number;
  idio: number;
  cost: number;
  /** The S&P's running return, scaled to the book's volatility, in bp. A reference. */
  spy: number;
  /** Cash at `CASH_ANNUAL_RATE` over the same sessions, in bp. A reference. */
  cash: number;
}

/** Cumulative P&L in bp, built from the daily rows the attribution wrote. */
export function cumulativePoints(snapshot: Snapshot, from: string | null = null): CumulativePoint[] {
  const scale = spyVolScale(snapshot);
  const rows = [...(snapshot.attribution?.live?.daily ?? [])]
    // Re-based to zero at the start: the series begins on the first row at or after
    // the chosen close and every running total below is measured from that zero.
    .filter((row) => !from || String(row.trade_date ?? "").slice(0, 10) >= from)
    .sort((a, b) => String(a.trade_date ?? "").localeCompare(String(b.trade_date ?? "")));
  let total = 0;
  let factor = 0;
  let idio = 0;
  let cost = 0;
  let spy = 0;
  let cash = 0;
  const cashPerSession = (CASH_ANNUAL_RATE * 1e4) / SESSIONS_PER_YEAR;
  // Every series starts at zero on the close just before the first session it
  // counts. A since panel is given that close as `from`: its first row is the
  // close itself, so all six lines are exactly zero there and the session that
  // ends on it (11-23's own rally) is not counted. The go-live panel has no row for
  // the close before the first live session, so it counts that first session
  // instead and its end label is the same number as the "P&L since go-live" card.
  const base = from ? 0 : -1;
  return rows.map((row, index) => {
    if (index > base) {
      total += (row.pnl_total ?? 0) * 1e4;
      factor += (row.pnl_factor ?? 0) * 1e4;
      idio += (row.pnl_idio ?? 0) * 1e4;
      cost += (row.pnl_cost ?? 0) * 1e4;
      // The two references are earned on the same capital over the same sessions,
      // so they are running totals like the rest and start from the same zero.
      spy += (row.market_return ?? 0) * 1e4 * scale;
      cash += cashPerSession;
    }
    return {
      date: String(row.trade_date ?? "").slice(0, 10),
      total,
      factor,
      idio,
      cost,
      spy,
      cash,
    };
  });
}

const COLORS = {
  total: "#191713",
  factor: "#0284c7",
  idio: "#059669",
  cost: "#e11d48",
  spy: "#64748b",
  cash: "#a16207",
} as const;

interface SeriesLine {
  key: "total" | "factor" | "idio" | "cost" | "spy" | "cash";
  word: string;
  color: string;
  width: number;
  /**
   * The dash the reference lines are drawn with. They are not parts of the total -
   * the book's own three are solid, and a dashed line says "this is what else the
   * same capital could have done" without adding a fourth term to the sum.
   */
  dash?: string;
}

/** The lines the chart draws, with the S&P's own volatility factor in its name. */
function seriesFor(scale: number): SeriesLine[] {
  return [
    { key: "total", word: "total", color: COLORS.total, width: 2.5 },
    { key: "factor", word: "factor", color: COLORS.factor, width: 2 },
    { key: "idio", word: "stock-specific", color: COLORS.idio, width: 2 },
    { key: "cost", word: "cost", color: COLORS.cost, width: 2 },
    {
      key: "spy",
      word: `S&P 500, scaled to the book's volatility (x${scale.toFixed(2)})`,
      color: COLORS.spy,
      width: 1.5,
      dash: "6 4",
    },
    {
      key: "cash",
      word: `cash ${(CASH_ANNUAL_RATE * 100).toFixed(2)}%/yr`,
      color: COLORS.cash,
      width: 1.5,
      dash: "2 3",
    },
  ];
}

const DAY_MS = 86_400_000;

/** A date as UTC midnight, so the axis is the same on every machine. */
function utcMidnight(date: string): number {
  const [year, month, day] = date.split("-").map(Number);
  return Date.UTC(year || 1970, (month || 1) - 1, day || 1);
}

/**
 * The charts are drawn in the card's own pixels rather than in a scaled viewBox.
 * A 2px line stays 2px and a 10px bar stays 10px at any window size, and the
 * drawing always fills the card: the width is measured on mount and again
 * whenever the card changes size.
 */
function useChartWidth(fallback: number): {
  ref: React.RefObject<HTMLDivElement | null>;
  width: number;
} {
  const ref = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(fallback);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return undefined;
    const measure = (): void => {
      const next = Math.round(node.getBoundingClientRect().width);
      if (next > 0) setWidth(next);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return { ref, width };
}

/** Four or five round numbers across the range, each with a light rule. */
function axisTicks(low: number, high: number): number[] {
  const span = high - low;
  const even = (): number[] => [0, 1, 2, 3, 4].map((index) => low + (span * index) / 4);
  if (!Number.isFinite(span) || span <= 0) return even();
  const rough = span / 4;
  const magnitude = Math.pow(10, Math.floor(Math.log10(rough)));
  // Whole steps only, and a tick set the chart can print: three to six labels,
  // counted from the step's own multiples so the end labels are round too. The
  // old guard asked for four or five and fell through to arithmetic divisions of
  // the range, which is how -41, -20, 21 and 42 reached the axis.
  const nice = [1, 2, 2.5, 5, 10];
  for (let scale = magnitude / 10; scale <= magnitude * 10; scale *= 10) {
    for (const step of nice.map((value) => value * scale)) {
      const first = Math.floor(low / step) * step;
      const last = Math.ceil(high / step) * step;
      const count = Math.round((last - first) / step) + 1;
      if (count < 3 || count > 6) continue;
      const ticks: number[] = [];
      for (let value = first; value <= last + step * 1e-6; value += step) {
        ticks.push(Math.round(value * 1e6) / 1e6);
      }
      return ticks;
    }
  }
  return even();
}

/**
 * Round ticks for a signed series, anchored at zero.
 *
 * A line that runs from +16 to -238 was labelled -238, -174, -111, -47 and 16:
 * five arithmetic divisions of the range, each one a number nobody reads. This
 * picks a whole step instead (50 bp here) and counts out from zero, so the labels
 * are 0, -50, -100, -150, -200, -250. The domain is widened to the end tick, not
 * the other way round, so the line is never clipped.
 */
function zeroAxis(low: number, high: number): { low: number; high: number; ticks: number[] } {
  const span = Math.max(Math.abs(low), Math.abs(high));
  const eligible = [10, 25, 50, 100, 250, 500, 1000, 2500, 5000];
  const step =
    eligible.find(
      (candidate) =>
        Math.floor(Math.abs(low) / candidate) +
          Math.floor(Math.abs(high) / candidate) +
          1 <=
        6,
    ) ?? Math.ceil(span / 5);
  const ticks: number[] = [];
  for (let value = 0; value >= Math.floor(low / step) * step; value -= step) {
    ticks.push(value);
  }
  for (let value = step; value <= high; value += step) {
    ticks.push(value);
  }
  ticks.sort((a, b) => a - b);
  const first = ticks[0] ?? Math.min(0, low);
  const last = ticks[ticks.length - 1] ?? Math.max(0, high);
  return { low: Math.min(low, first), high: Math.max(high, last), ticks };
}

/** The sessions the axis spans, plus the next rebalance when it is still ahead. */
function plotDates(dates: Array<string | null | undefined>, next?: string | null): string[] {
  const sorted = [...new Set(dates.filter((date): date is string => Boolean(date)))].sort();
  if (!sorted.length) return sorted;
  if (next && next > sorted[sorted.length - 1]) sorted.push(next);
  return sorted;
}

/**
 * How wide a plot has to be before a label sits beside its neighbour rather than on
 * top of it. On the phone a weekly date and a rebalance word are both wider than the
 * gap between them, so the axis keeps every second tick and a mark keeps only its
 * dashed line: the line is the fact, the word is the convenience.
 */
const NARROW_PLOT = 520;

/**
 * The items a plot has room for, at least `minGap` pixels apart, always keeping the
 * last one: the newest week still gets its date and the next rebalance still gets its
 * word. A neighbour too close to that last one gives way to it rather than crowding
 * it.
 */
function thinned<T>(items: T[], at: (item: T) => number, minGap: number): T[] {
  if (items.length === 0) return items;
  const kept: T[] = [];
  for (const item of items.slice(0, -1)) {
    const previous = kept.length ? at(kept[kept.length - 1]) : Number.NEGATIVE_INFINITY;
    if (at(item) - previous >= minGap) kept.push(item);
  }
  kept.push(items[items.length - 1]);
  while (kept.length > 1 && at(kept[kept.length - 1]) - at(kept[kept.length - 2]) < minGap) {
    kept.splice(kept.length - 2, 1);
  }
  return kept;
}

/** The gap a plot of this width can carry: none when it is wide, a label's worth when it is not. */
function labelGap(frame: PlotFrame, minGap: number): number {
  return frame.right - frame.left >= NARROW_PLOT ? 0 : minGap;
}

/** One date label a week, read off the calendar rather than every nth point. */
function weeklyTicks(dates: string[]): string[] {
  const ticks: string[] = [];
  let previous = Number.NEGATIVE_INFINITY;
  for (const date of dates) {
    const value = utcMidnight(date);
    if (previous === Number.NEGATIVE_INFINITY || value - previous >= 6 * DAY_MS) {
      ticks.push(date);
      previous = value;
    }
  }
  return ticks;
}

interface PlotFrame {
  left: number;
  right: number;
  top: number;
  bottom: number;
  x: (date: string) => number;
}

function plotFrame(
  dates: string[],
  width: number,
  height: number,
  pad: { left: number; right: number; top: number; bottom: number },
): PlotFrame {
  const first = utcMidnight(dates[0]);
  const last = utcMidnight(dates[dates.length - 1]);
  const span = last - first;
  const left = pad.left;
  const right = Math.max(left + 24, width - pad.right);
  return {
    left,
    right,
    top: pad.top,
    bottom: height - pad.bottom,
    x: (date: string) =>
      span === 0 ? (left + right) / 2 : left + ((utcMidnight(date) - first) / span) * (right - left),
  };
}

interface RebalanceMark {
  date: string;
  future: boolean;
}

/** The rebalances the axis can carry: the closes behind it and the next one ahead. */
function rebalanceMarks(snapshot: Snapshot, known: Set<string>): RebalanceMark[] {
  const strip = snapshot.monthly?.cadence_strip;
  const past = [
    ...new Set([
      ...(snapshot.monthly?.rebalance_dates ?? []),
      ...(strip?.last_rebalance ? [strip.last_rebalance] : []),
    ]),
  ]
    .filter((date) => known.has(date))
    .sort();
  const marks: RebalanceMark[] = past.map((date) => ({ date, future: false }));
  const next = strip?.next_rebalance ?? null;
  if (next && !known.has(next)) marks.push({ date: next, future: true });
  return marks;
}

/** The hover title every chart carries: the day, all four parts, and any references. */
function pointTitle(
  date: string,
  total: number,
  factor: number,
  idio: number,
  cost: number,
  spy?: number,
  cash?: number,
): string {
  const parts =
    `${date}: total ${total.toFixed(1)} bp, factor ${factor.toFixed(1)} bp, ` +
    `stock-specific ${idio.toFixed(1)} bp, cost ${cost.toFixed(1)} bp`;
  const extras: string[] = [];
  if (spy !== undefined) extras.push(`S&P 500 ${spy.toFixed(1)} bp`);
  if (cash !== undefined) extras.push(`cash ${cash.toFixed(1)} bp`);
  return extras.length ? `${parts}, ${extras.join(", ")}` : parts;
}

export function CumulativeChart({ snapshot, since = null }: { snapshot: Snapshot; since?: string | null }) {
  const points = cumulativePoints(snapshot, since);
  const series = seriesFor(spyVolScale(snapshot));
  // The S&P is the one line the reader can take off the picture; it starts on.
  const [spyOn, setSpyOn] = useState(true);
  const shown = series.filter((line) => spyOn || line.key !== "spy");
  const { ref, width } = useChartWidth(680);
  if (points.length === 0) {
    return (
      <div ref={ref} className="mt-1 w-full">
        <p data-overview-cumulative="absent" className="text-xs text-slate-500">
          {since
            ? `no attributed session on or after ${since}, so there is no line to draw from it.`
            : "no attributed session yet, so there is no P&L line to draw."}
        </p>
      </div>
    );
  }
  const height = 300;
  const pad = { left: 46, right: 64, top: 24, bottom: 26 };
  const dates = plotDates(
    points.map((point) => point.date),
    snapshot.monthly?.cadence_strip?.next_rebalance,
  );
  const frame = plotFrame(dates, width, height, pad);
  // Only the lines that are drawn set the axis: hiding the S&P refits the plot
  // to the book's own lines and cash rather than leaving them a quarter as tall.
  const values = points.flatMap((point) => [
    point.total,
    point.factor,
    point.idio,
    point.cost,
    ...(spyOn ? [point.spy] : []),
    point.cash,
  ]);
  const axis = zeroAxis(Math.min(0, ...values), Math.max(0, ...values));
  const low = axis.low;
  const high = axis.high;
  const span = high - low || 1;
  const y = (value: number): number =>
    frame.top + ((high - value) / span) * (frame.bottom - frame.top);
  const known = new Set(points.map((point) => point.date));
  const marks = rebalanceMarks(snapshot, known);
  // What the axis can carry at this width, rather than what the calendar offers.
  const ticks = thinned(weeklyTicks(dates), (date) => frame.x(date), labelGap(frame, 64));
  const labelled = new Set(
    thinned(marks, (mark) => frame.x(mark.date), labelGap(frame, 112)).map((mark) => mark.date),
  );
  const last = points[points.length - 1];
  const endLabels = shown
    .map((line) => ({
      series: line,
      value: last[line.key],
      at: y(last[line.key]),
    }))
    .sort((a, b) => a.at - b.at);
  for (let index = 1; index < endLabels.length; index += 1) {
    if (endLabels[index].at - endLabels[index - 1].at < 11) {
      endLabels[index].at = endLabels[index - 1].at + 11;
    }
  }
  const band = (index: number): { x: number; width: number } => {
    const here = frame.x(points[index].date);
    const before = index === 0 ? frame.left : (here + frame.x(points[index - 1].date)) / 2;
    const after =
      index === points.length - 1
        ? here + Math.max(2, here - before)
        : (here + frame.x(points[index + 1].date)) / 2;
    return { x: before, width: Math.max(2, after - before) };
  };

  return (
    <div ref={ref} className="mt-1 w-full">
      <ul className="mb-1 flex flex-wrap gap-x-3 gap-y-1 text-[0.7rem] text-slate-600">
        {series.map((line) => {
          const swatch = (
            <>
              <span
                aria-hidden="true"
                className="inline-block w-4"
                style={{ background: line.color, height: line.width }}
              />
              {line.word}
            </>
          );
          if (line.key !== "spy") {
            return (
              <li key={line.key} data-legend={line.key} className="flex items-center gap-1">
                {swatch}
              </li>
            );
          }
          // The S&P can be taken off the picture and put back: the switch is the
          // legend entry itself, so there is one place that names the line.
          return (
            <li key={line.key} data-legend={line.key}>
              <button
                type="button"
                aria-pressed={spyOn}
                data-legend-toggle="spy"
                onClick={() => setSpyOn((on) => !on)}
                className={`flex items-center gap-1 rounded px-0.5 ${
                  spyOn ? "" : "text-slate-400 line-through"
                }`}
              >
                {swatch}
              </button>
            </li>
          );
        })}
      </ul>
      <svg
        role="img"
        aria-label="cumulative P&L in basis points"
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        className="block w-full"
        data-overview-cumulative={since ? "since" : "true"}
        data-since-chart={since ?? undefined}
      >
        <rect
          x={frame.x(last.date)}
          y={frame.top}
          width={Math.max(0, frame.right - frame.x(last.date))}
          height={frame.bottom - frame.top}
          fill="#191713"
          fillOpacity="0.03"
          data-future-band="true"
        />
        {axis.ticks.map((tick) => (
          <g key={`grid-${tick}`} data-gridline={tick}>
            <line
              x1={frame.left}
              x2={frame.right}
              y1={y(tick)}
              y2={y(tick)}
              stroke="#d6d1c5"
              strokeWidth="1"
            />
            <text
              x={frame.left - 5}
              y={y(tick) + 3}
              textAnchor="end"
              fontSize="9"
              className="fill-slate-500"
            >
              {tick.toFixed(0)}
            </text>
          </g>
        ))}
        <line
          x1={frame.left}
          x2={frame.right}
          y1={y(0)}
          y2={y(0)}
          stroke="#57534a"
          strokeWidth="1.6"
          data-zero-line="true"
        />
        <text x={4} y={frame.top - 10} fontSize="9" className="fill-slate-500">
          bp
        </text>
        {ticks.map((date) => (
          <g key={`week-${date}`} data-x-tick={date}>
            <line
              x1={frame.x(date)}
              x2={frame.x(date)}
              y1={frame.bottom}
              y2={frame.bottom + 4}
              stroke="#bdb7a9"
            />
            <text
              x={frame.x(date)}
              y={height - 6}
              textAnchor="middle"
              fontSize="9"
              className="fill-slate-500"
            >
              {dayShort(date)}
            </text>
          </g>
        ))}
        {marks.map((mark) => (
          <g
            key={mark.date}
            data-overview-rebalance={mark.date}
            data-rebalance-future={mark.future ? "true" : "false"}
          >
            <line
              x1={frame.x(mark.date)}
              x2={frame.x(mark.date)}
              y1={frame.top}
              y2={frame.bottom}
              stroke={mark.future ? "#bdb7a9" : "#8f897c"}
              strokeWidth="1"
              strokeDasharray="3 3"
            />
            {labelled.has(mark.date) ? (
              <text
                x={frame.x(mark.date) + (frame.x(mark.date) > frame.right - 90 ? -3 : 3)}
                y={frame.top - 10}
                textAnchor={frame.x(mark.date) > frame.right - 90 ? "end" : "start"}
                fontSize="9"
                className="fill-slate-500"
              >
                {mark.future
                  ? `next rebalance ${dayShort(mark.date)}`
                  : `rebalance ${dayShort(mark.date)}`}
              </text>
            ) : null}
          </g>
        ))}
        {shown.map((series) => (
          <path
            key={series.key}
            d={points
              .map(
                (point, index) =>
                  `${index === 0 ? "M" : "L"}${frame.x(point.date).toFixed(1)},${y(
                    point[series.key],
                  ).toFixed(1)}`,
              )
              .join(" ")}
            fill="none"
            stroke={series.color}
            strokeWidth={series.width}
            strokeDasharray={series.dash}
            strokeLinecap="round"
            strokeLinejoin="round"
            data-series={series.key}
          />
        ))}
        {endLabels.map((label) => (
          <text
            key={`label-${label.series.key}`}
            x={frame.x(last.date) + 6}
            y={label.at + 3}
            fontSize="10"
            fontWeight="600"
            fill={label.series.color}
            data-line-label={label.series.key}
          >
            {`${label.value >= 0 ? "+" : ""}${label.value.toFixed(0)}`}
          </text>
        ))}
        {points.map((point, index) => {
          const hit = band(index);
          return (
            <rect
              key={`hit-${point.date}`}
              data-hover-point={point.date}
              x={hit.x}
              y={frame.top}
              width={hit.width}
              height={frame.bottom - frame.top}
              fill="transparent"
              pointerEvents="all"
            >
              <title>
                {pointTitle(
                  point.date,
                  point.total,
                  point.factor,
                  point.idio,
                  point.cost,
                  spyOn ? point.spy : undefined,
                  point.cash,
                )}
              </title>
            </rect>
          );
        })}
      </svg>
    </div>
  );
}

function DailyBars({ snapshot }: { snapshot: Snapshot }) {
  const rows = [...(snapshot.attribution?.live?.daily ?? [])].sort((a, b) =>
    String(a.trade_date ?? "").localeCompare(String(b.trade_date ?? "")),
  );
  const { ref, width } = useChartWidth(680);
  if (rows.length === 0) {
    return (
      <div ref={ref} className="mt-1 w-full">
        <p data-overview-daily="absent" className="text-xs text-slate-500">
          no attributed session yet, so there are no daily bars to draw.
        </p>
      </div>
    );
  }
  const height = 240;
  const pad = { left: 46, right: 24, top: 22, bottom: 26 };
  const dates = plotDates(
    rows.map((row) => String(row.trade_date ?? "").slice(0, 10)),
    snapshot.monthly?.cadence_strip?.next_rebalance,
  );
  const frame = plotFrame(dates, width, height, pad);
  const values = rows.map((row) => (row.pnl_total ?? 0) * 1e4);
  const low = Math.min(0, ...values);
  const high = Math.max(0, ...values);
  const span = high - low || 1;
  const y = (value: number): number =>
    frame.top + ((high - value) / span) * (frame.bottom - frame.top);
  const days = Math.max(
    1,
    (utcMidnight(dates[dates.length - 1]) - utcMidnight(dates[0])) / DAY_MS,
  );
  const pixelsPerDay = (frame.right - frame.left) / days;
  const gaps = dates
    .slice(1)
    .map((date, index) => (utcMidnight(date) - utcMidnight(dates[index])) / DAY_MS)
    .filter((gap) => gap > 0);
  const gapDays = gaps.length ? Math.min(...gaps) : 1;
  const barWidth = Math.max(3, Math.min(18, pixelsPerDay * gapDays * 0.62));
  const known = new Set(rows.map((row) => String(row.trade_date ?? "").slice(0, 10)));
  const marks = rebalanceMarks(snapshot, known);
  const ticks = thinned(weeklyTicks(dates), (date) => frame.x(date), labelGap(frame, 44));

  return (
    <div ref={ref} className="mt-1 w-full">
      <svg
        role="img"
        aria-label="daily P&L in basis points"
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        className="block w-full"
        data-overview-daily="true"
      >
        <rect
          x={frame.x(dates[dates.length - 1])}
          y={frame.top}
          width={Math.max(0, frame.right - frame.x(dates[dates.length - 1]))}
          height={frame.bottom - frame.top}
          fill="#191713"
          fillOpacity="0.03"
          data-future-band="true"
        />
        {axisTicks(low, high).map((tick) => (
          <g key={`grid-${tick}`} data-gridline={tick}>
            <line
              x1={frame.left}
              x2={frame.right}
              y1={y(tick)}
              y2={y(tick)}
              stroke="#d6d1c5"
              strokeWidth="1"
            />
            <text
              x={frame.left - 5}
              y={y(tick) + 3}
              textAnchor="end"
              fontSize="9"
              className="fill-slate-500"
            >
              {tick.toFixed(0)}
            </text>
          </g>
        ))}
        <line
          x1={frame.left}
          x2={frame.right}
          y1={y(0)}
          y2={y(0)}
          stroke="#57534a"
          strokeWidth="1.6"
          data-zero-line="true"
        />
        <text x={4} y={frame.top - 8} fontSize="9" className="fill-slate-500">
          bp
        </text>
        {ticks.map((date) => (
          <g key={`week-${date}`} data-x-tick={date}>
            <line
              x1={frame.x(date)}
              x2={frame.x(date)}
              y1={frame.bottom}
              y2={frame.bottom + 4}
              stroke="#bdb7a9"
            />
            <text
              x={frame.x(date)}
              y={height - 6}
              textAnchor="middle"
              fontSize="9"
              className="fill-slate-500"
            >
              {dayShort(date)}
            </text>
          </g>
        ))}
        {marks.map((mark) => (
          <g
            key={mark.date}
            data-daily-rebalance={mark.date}
            data-rebalance-future={mark.future ? "true" : "false"}
          >
            <line
              x1={frame.x(mark.date)}
              x2={frame.x(mark.date)}
              y1={frame.top}
              y2={frame.bottom}
              stroke={mark.future ? "#bdb7a9" : "#8f897c"}
              strokeWidth="1"
              strokeDasharray="3 3"
            />
            {mark.future ? (
              <text
                x={frame.right - 2}
                y={frame.top - 8}
                textAnchor="end"
                fontSize="9"
                className="fill-slate-500"
              >
                {"next rebalance "}
                {dayShort(mark.date)}
              </text>
            ) : null}
          </g>
        ))}
        {rows.map((row, index) => {
          const date = String(row.trade_date ?? "").slice(0, 10);
          const value = (row.pnl_total ?? 0) * 1e4;
          const top = Math.min(y(0), y(value));
          const heightOfBar = Math.max(1, Math.abs(y(0) - y(value)));
          return (
            <rect
              key={row.trade_date ?? index}
              data-daily-bar={row.trade_date ?? index}
              x={frame.x(date) - barWidth / 2}
              y={top}
              width={barWidth}
              height={heightOfBar}
              fill={value >= 0 ? "var(--efb-up-fill)" : "var(--efb-down-fill)"}
            >
              <title>
                {pointTitle(
                  date,
                  value,
                  (row.pnl_factor ?? 0) * 1e4,
                  (row.pnl_idio ?? 0) * 1e4,
                  (row.pnl_cost ?? 0) * 1e4,
                )}
              </title>
            </rect>
          );
        })}
      </svg>
    </div>
  );
}

interface ExposureRow {
  factor: string;
  afterHedge: number;
  now: number | null;
}

const factorLabel = (key: string): string => {
  const known: Record<string, string> = {
    beta: "Beta",
    liquidity: "Liquidity",
    market: "Market",
    momentum: "Momentum",
    resid_vol: "Residual vol",
    reversal: "Reversal",
    size: "Size",
  };
  if (known[key]) return known[key];
  if (key.startsWith("sector_")) return sectorLabel(Number(key.slice(7)));
  return key.replace(/_/g, " ");
};

/**
 * The factor name on the chart's x axis, short enough to stand on its head.
 *
 * The full names are right on a tooltip and too long under a 36-pixel column:
 * "Consumer Discretionary" written sideways runs past its neighbour. The short
 * form is the same sector, abbreviated the way a table would abbreviate it.
 */
const AXIS_SHORT: Record<string, string> = {
  "Consumer Discretionary": "Cons. disc.",
  "Consumer Staples": "Cons. stpls.",
  "Information Technology": "Info tech",
  "Communication Services": "Comm. svcs",
  "Health Care": "Health care",
  "Real Estate": "Real estate",
};

const axisLabel = (key: string): string => AXIS_SHORT[factorLabel(key)] ?? factorLabel(key);

/** The rebalance's after-hedge exposures beside the book's latest ones. */
export function exposureRows(snapshot: Snapshot): ExposureRow[] {
  const anchor = snapshot.monthly?.anchor_exposures?.after ?? null;
  if (!anchor) return [];
  const nowVector =
    snapshot.exposures_after_hedge && Object.keys(snapshot.exposures_after_hedge).length
      ? snapshot.exposures_after_hedge
      : {};
  return Object.keys(anchor)
    .filter((key) => !key.startsWith("realized") && !key.startsWith("residual_exposure"))
    .map((factor) => {
      const afterHedge = anchor[factor];
      const now = nowVector[factor];
      return {
        factor,
        afterHedge: typeof afterHedge === "number" && Number.isFinite(afterHedge) ? afterHedge : 0,
        now: typeof now === "number" && Number.isFinite(now) ? now : null,
      };
    });
}

function ExposureBars({ snapshot }: { snapshot: Snapshot }) {
  const all = exposureRows(snapshot);
  const { ref, width } = useChartWidth(680);
  if (all.length === 0) {
    return (
      <div ref={ref} className="mt-1 w-full">
        <p data-overview-exposures="absent" className="text-xs text-slate-500">
          this document carries no rebalance hedge footprint, so there is nothing to compare.
        </p>
      </div>
    );
  }
  // The biggest exposures come first: the reader is looking for what is large,
  // not for the risk model's own key order.
  const rows = [...all].sort((a, b) => sizeOf(b) - sizeOf(a));
  const worst = Math.max(...rows.map(sizeOf));
  // One column per factor, read left to right on the x axis, growing up for a
  // long exposure and down for a short one. The frame is the daily chart's: the
  // same 240 pixels of height and the same measured width, so the pair reads as
  // one picture and a column can be compared with a day's bar.
  const height = 240;
  const pad = { left: 46, right: 24, top: 22, bottom: 64 };
  const plotLeft = pad.left;
  const plotRight = Math.max(plotLeft + 40, width - pad.right);
  const top = pad.top;
  const bottom = height - pad.bottom;
  const threshold = 0.05;
  // Symmetric about zero, so the middle of the frame is flat exposure and a long
  // and a short of the same size stand the same height on opposite sides.
  const scale = Math.max(threshold, worst) * 1.12;
  const y = (value: number): number => top + ((scale - value) / (2 * scale)) * (bottom - top);
  const zero = y(0);
  const groupWidth = (plotRight - plotLeft) / rows.length;
  const barWidth = Math.max(3, Math.min(12, groupWidth * 0.3));
  const reach = (value: number): number => Math.max(1, Math.abs(y(value) - zero));
  const centreOf = (index: number): number => plotLeft + (index + 0.5) * groupWidth;

  return (
    <div ref={ref} className="mt-1 w-full">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 text-[0.7rem] text-slate-600">
        <p data-exposure-header="true">
          worst exposure {percent(worst)} of the {percent(threshold, 0)} limit
        </p>
        <p className="flex items-center gap-3">
          <span className="flex items-center gap-1">
            <span aria-hidden="true" className="inline-block h-2.5 w-2.5" style={{ background: "#8f897c" }} />
            after the hedge
          </span>
          <span className="flex items-center gap-1">
            <span aria-hidden="true" className="inline-block h-2.5 w-2.5" style={{ background: "#0284c7" }} />
            now
          </span>
        </p>
      </div>
      <svg
        role="img"
        aria-label="factor exposures after the rebalance hedge and now"
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        className="block w-full"
        data-overview-exposures="true"
      >
        {/* Past the 5% guard, tinted above and below, so a column that reaches the
            tint is at the limit and one near the middle is close to flat. */}
        <rect
          x={plotLeft}
          y={top}
          width={Math.max(0, plotRight - plotLeft)}
          height={Math.max(0, y(threshold) - top)}
          fill="#f59e0b"
          fillOpacity="0.08"
          data-limit-band="right"
        />
        <rect
          x={plotLeft}
          y={y(-threshold)}
          width={Math.max(0, plotRight - plotLeft)}
          height={Math.max(0, bottom - y(-threshold))}
          fill="#f59e0b"
          fillOpacity="0.08"
          data-limit-band="left"
        />
        {axisTicks(-scale, scale).map((tick) => (
          <g key={`exposure-grid-${tick}`} data-gridline={tick}>
            <line
              x1={plotLeft}
              x2={plotRight}
              y1={y(tick)}
              y2={y(tick)}
              stroke="#d6d1c5"
              strokeWidth="1"
            />
            <text
              x={plotLeft - 5}
              y={y(tick) + 3}
              textAnchor="end"
              fontSize="9"
              className="fill-slate-500"
            >
              {percent(tick, 0)}
            </text>
          </g>
        ))}
        <line
          x1={plotLeft}
          x2={plotRight}
          y1={zero}
          y2={zero}
          stroke="#57534a"
          strokeWidth="1.6"
          data-zero-line="true"
        />
        <text x={4} y={top - 8} fontSize="9" className="fill-slate-500">
          % of NAV
        </text>
        {[threshold, -threshold].map((value) => (
          <g key={value}>
            <line
              x1={plotLeft}
              x2={plotRight}
              y1={y(value)}
              y2={y(value)}
              stroke="#f59e0b"
              strokeDasharray="3 3"
              data-threshold="5"
            />
            <text
              x={plotRight + 3}
              y={y(value) + 3}
              fontSize="9"
              className="fill-amber-700"
            >
              {value > 0 ? "+5%" : "-5%"}
            </text>
          </g>
        ))}
        {rows.map((row, index) => {
          const centre = centreOf(index);
          return (
            <g key={row.factor} data-exposure-factor={row.factor}>
              {/* Grey is where the rebalance's hedge left it; blue is where the
                  book carries it now. Two columns per factor, side by side. */}
              <rect
                x={centre - barWidth - 1}
                y={row.afterHedge >= 0 ? y(row.afterHedge) : zero}
                width={barWidth}
                height={reach(row.afterHedge)}
                fill="#8f897c"
                data-exposure-series="after-hedge"
              >
                <title>
                  {`${factorLabel(row.factor)}, after the hedge ${percent(row.afterHedge)}`}
                </title>
              </rect>
              {row.now === null ? null : (
                <rect
                  x={centre + 1}
                  y={row.now >= 0 ? y(row.now) : zero}
                  width={barWidth}
                  height={reach(row.now)}
                  fill="#0284c7"
                  data-exposure-series="now"
                >
                  <title>
                    {`${factorLabel(row.factor)}, now ${percent(row.now)}`}
                  </title>
                </rect>
              )}
              <text
                x={centre}
                y={bottom + 6}
                textAnchor="end"
                fontSize="8"
                transform={`rotate(-90 ${centre} ${bottom + 6})`}
                className="fill-slate-600"
              >
                {axisLabel(row.factor)}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

/** The size a row is sorted and headed by: the larger of its two readings. */
function sizeOf(row: ExposureRow): number {
  return Math.max(Math.abs(row.afterHedge), Math.abs(row.now ?? 0));
}

/** One line per thing a person has to look at, and nothing when there is none. */
export interface OverviewException {
  key: string;
  text: string;
  /** The name a line is about, when it is about one, so two sources cannot double it. */
  ticker?: string;
}

export function overviewExceptions(
  snapshot: Snapshot,
  state: RunState,
  reconciled: Reconciliation,
  exceptions: Exceptions,
): OverviewException[] {
  const lines: OverviewException[] = [];
  const seen = new Map<string, OverviewException>();
  const add = (key: string, text: string, ticker?: string): void => {
    // The same name can arrive from the holdings table, tonight's unsendable legs
    // and the account's departures. One card per fact is the rule: the first source
    // that knows what happened to it wins, and a reader never counts KVUE twice.
    const dedupe = ticker ?? key;
    if (seen.has(dedupe)) return;
    const row = { key, text, ticker };
    seen.set(dedupe, row);
    lines.push(row);
  };
  const heldDollars = (ticker: string): number | null => {
    const name = (snapshot.actual_holdings?.names ?? []).find((entry) => entry.ticker === ticker);
    const value = name?.notional;
    return typeof value === "number" && Number.isFinite(value) ? Math.abs(value) : null;
  };
  if (!state.ok) add("run", `${state.headline}. ${state.detail}`);
  if (reconciled.unresolved > 0) {
    add(
      "reconciliation",
      `${reconciled.unresolved} reconciliation check(s) unresolved, see Operations`,
    );
  }
  for (const row of holdingsRows(snapshot.monthly, snapshot)) {
    if (row.retired) {
      // A retired name the account no longer carries is history, not a thing to
      // look at: on 11-25 KVUE converted to KMB, so the account holds none of it
      // and there is nothing stuck and nothing to do. The line is dropped only
      // when there is an account read that says so; without one, the document
      // cannot know and the old line stands.
      const accountNames = snapshot.actual_holdings?.names ?? null;
      if (accountNames && heldDollars(row.ticker) === null) continue;
      const note = row.note ?? "retired, owed, cannot be traded";
      const acquired = /retired \(([^)]+)\)/.exec(note)?.[1];
      const by = acquired ? acquired.replace(/^acquired by /i, "") : null;
      const value = heldDollars(row.ticker) ?? row.gap_usd ?? null;
      const held = value === null ? "held" : `held ${dollars(value)}`;
      add(
        row.ticker,
        `${row.ticker}: ${by ? `acquired by ${by}` : "retired"}, symbol inactive, ${held}, cannot be traded`,
        row.ticker,
      );
    } else if (row.owed) {
      const dollarsSuffix =
        row.gap_usd === null || row.gap_usd === undefined
          ? ""
          : `, ${dollars(Math.abs(row.gap_usd))}`;
      add(row.ticker, `${row.ticker}: owed and cannot be traded${dollarsSuffix}`, row.ticker);
    }
  }
  for (const leg of snapshot.monthly?.tonight?.cannot_send ?? []) {
    // The same rule as the retired row above: a leg for a symbol the broker has
    // no live market for, on a name the account no longer carries, is the tail of
    // a position that has already gone. Nothing can be sent for it and nothing is
    // owed, so it is not a thing to look at.
    const accountNames = snapshot.actual_holdings?.names ?? null;
    const untradeable = /INACTIVE|SYMBOL_NOT_FOUND|NOT_FOUND/i.test(String(leg.code ?? ""));
    if (accountNames && untradeable && heldDollars(leg.ticker) === null) continue;
    add(
      `cannot-send-${leg.ticker}`,
      `${leg.ticker}: ${dollars(leg.usd)} owed, cannot be sent (${
        legReasonWord(leg.code) || "no reason recorded"
      })`,
      leg.ticker,
    );
  }
  // A name the document already explains as acquired is not an unexplained exit:
  // the retired row carries the buyer, the shares came back as the acquirer's, and
  // there was never an order to fill. Listing it as "left with no order behind it"
  // asks a reader to chase a conversion the page already describes.
  const acquired = new Set(
    holdingsRows(snapshot.monthly, snapshot)
      .filter((row) => row.retired && /acquired by/i.test(row.note ?? ""))
      .map((row) => row.ticker),
  );
  for (const name of snapshot.actual_holdings?.exits?.names ?? []) {
    if (acquired.has(name.ticker)) continue;
    add(
      `exit-${name.ticker}`,
      `${name.ticker}: left the account with no order behind it, ${dollars(name.notional)}`,
      name.ticker,
    );
  }
  for (const entry of exceptions.unexpected) {
    add(entry.ticker, `${entry.ticker}: ${entry.why}`, entry.ticker);
  }
  return lines;
}

const TONE_BANNER: Record<Tone, string> = {
  bad: "border-red-500 bg-red-50 text-red-900",
  warn: "border-amber-400 bg-amber-50 text-amber-900",
  info: "border-slate-300 bg-slate-50 text-slate-700",
  good: "border-emerald-300 bg-emerald-50 text-emerald-900",
};

function ExceptionBanner({
  state,
  lines,
}: {
  state: RunState;
  lines: OverviewException[];
}) {
  const tone: Tone = lines.length === 0 ? "good" : state.tone === "bad" ? "bad" : "warn";
  const role = tone === "bad" ? "alert" : "status";
  const shown = lines.slice(0, 8);
  return (
    <section
      data-exception-banner={lines.length === 0 ? "clear" : "attention"}
      data-tone={tone}
      role={role}
      className={`rounded border-l-4 px-3 py-2 ${TONE_BANNER[tone]}`}
    >
      <p className="text-sm font-semibold">
        {lines.length === 0 ? "All clear" : "Needs attention"}
        <Info title="needs attention">
          the short list of things on the account or the run that a person should look
          at, and nothing else. An empty list says All clear. Example: KVUE is here
          because the book still holds it and it can no longer be traded.
        </Info>
      </p>
      {lines.length === 0 ? (
        <p className="text-xs">nothing on the account or the run needs attention today.</p>
      ) : (
        <ul className="mt-1 flex flex-col gap-1 text-sm">
          {shown.map((line) => (
            <li
              key={line.key}
              data-exception={line.key}
              className="rounded border border-slate-300/70 bg-white/70 px-2 py-1"
            >
              {line.text}
            </li>
          ))}
          {lines.length > shown.length ? (
            <li data-exception-more="true">
              and {lines.length - shown.length} more, see Operations
            </li>
          ) : null}
        </ul>
      )}
    </section>
  );
}

function CadencePill({ monthly }: { monthly?: MonthlyBlock | null }) {
  const strip = monthly?.cadence_strip;
  if (!strip) {
    return (
      <p data-cadence-pill="absent" className="text-sm text-slate-600">
        no cadence calendar on this document
      </p>
    );
  }
  const next = dayShort(strip.next_rebalance);
  if (strip.day === "rebalance") {
    return (
      <p
        data-cadence-pill="rebalance"
        className="inline-block rounded-full border border-emerald-300 bg-emerald-50 px-3 py-1 text-sm font-semibold text-emerald-900"
      >
        rebalance day, next {next}
      </p>
    );
  }
  if (strip.k === null || strip.k === undefined || strip.k === 1) {
    return (
      <p
        data-cadence-pill="daily"
        className="inline-block rounded-full border border-slate-300 bg-slate-50 px-3 py-1 text-sm font-semibold text-slate-800"
      >
        daily cadence, next {next}
      </p>
    );
  }
  // The place in the cycle, not the raw offset: the offset counts from the fixed
  // 10-23 origin and runs past k, so it printed "hold day 23 of 21".
  const cycle = strip.day_in_cycle ?? ((strip.offset ?? 0) % (strip.k || 21));
  const day = cycle === 0 ? 1 : cycle;
  return (
    <p
      data-cadence-pill="hold"
      className="inline-block rounded-full border border-slate-300 bg-slate-50 px-3 py-1 text-sm font-semibold text-slate-800"
    >
      hold day {day} of {strip.k}, next rebalance {next}
    </p>
  );
}

/** The drift bar is counted in ten: one segment per tenth of the guard's limit. */
const DRIFT_SEGMENTS = 10;

function DriftGuard({ monthly }: { monthly?: MonthlyBlock | null }) {
  const guard = monthly?.cadence_strip?.guard;
  const worst = guard?.worst_abs_exposure ?? null;
  const threshold = guard?.threshold ?? null;
  const limit = threshold ?? 0.05;
  if (worst === null) {
    return <p className="text-sm text-slate-500">no drift reading on this document</p>;
  }
  const ratio = limit > 0 ? Math.min(1, Math.max(0, worst / limit)) : 0;
  const over = limit > 0 && worst > limit;
  const lit = worst > 0 ? Math.max(1, Math.round(ratio * DRIFT_SEGMENTS)) : 0;
  return (
    <div data-drift-guard="true" className="mt-1">
      {/* A firing night states both ends, not just the reading it left: "fired:
          8.16% -> 0.24%" is what the guard did, and a single percentage beside a
          bar does not say whether it acted. */}
      <p className="font-mono text-sm font-semibold tabular-nums text-slate-900">
        {guard?.fired && guard?.exposure_after !== null && guard?.exposure_after !== undefined
          ? `fired: ${percent(worst)} -> ${percent(guard.exposure_after)}`
          : `${percent(worst)} of ${percent(limit, 0)}`}
      </p>
      {/* Ten segments rather than a continuous fill: a tenth of the limit each, so
          the count says how much of the guard's 5% the book is using without a reader
          estimating a length, and a bar that reaches the last segment is the day the
          guard acts. A reading above zero always lights one, because a book away from
          its target is not a book at zero. */}
      <div
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(ratio * 100)}
        data-segments={DRIFT_SEGMENTS}
        className="efb-drift-bar mt-1"
      >
        {Array.from({ length: DRIFT_SEGMENTS }, (_, index) => (
          <span
            key={index}
            className={`efb-seg${index < lit ? (over ? " efb-seg-over" : " efb-seg-on") : ""}`}
          />
        ))}
      </div>
    </div>
  );
}

function LastRun({ snapshot, state, now }: { snapshot: Snapshot; state: RunState; now: Date }) {
  const written = freshness(snapshot);
  return (
    <div data-last-run="true" className="mt-1">
      <p className="text-sm font-semibold text-slate-900">{state.pill}</p>
      <p className="text-xs text-slate-500">
        {written.at === null
          ? "no write recorded"
          : `${etDateTime(written.at) ?? "unknown"} (${ageText(written.at, now)})`}
      </p>
    </div>
  );
}

export function Overview({
  snapshot,
  state,
  reconciled,
  exceptions,
  now,
  start = null,
  startReason = null,
}: {
  snapshot: Snapshot;
  state: RunState;
  reconciled: Reconciliation;
  exceptions: Exceptions;
  now: Date;
  /** The close the "since" readings start from, or null when the document has none. */
  start?: string | null;
  startReason?: string | null;
}) {
  const nav = snapshot.book?.gross_notional && snapshot.book?.gross
    ? snapshot.book.gross_notional / snapshot.book.gross
    : null;
  const latest = lastDay(snapshot);
  const todayValue = latest?.pnl_total ?? null;
  const cumulative = snapshot.attribution?.live?.cumulative;
  const lines = overviewExceptions(snapshot, state, reconciled, exceptions);
  const monthly = snapshot.monthly;
  const totalSince = cumulative?.pnl_total ?? null;
  const lastDate = latest?.trade_date ? dayShort(latest.trade_date) : null;
  const written = freshness(snapshot);
  // The same daily rows, summed from the chosen close instead of from the first
  // session. It is an addition to the tab, not a replacement: the go-live figures
  // above it are untouched, so the page says both what the book has done since it
  // opened and what it has done since the close the reader picked.
  const since = pnlSince(snapshot, start);
  const sinceBp = (value: number | null | undefined): string =>
    value === null || value === undefined ? "n/a" : `${value >= 0 ? "+" : ""}${value.toFixed(1)} bp`;
  const exposureNow = exposureRows(snapshot);
  const worstNow = exposureNow.length
    ? Math.max(...exposureNow.map((row) => Math.abs(row.now ?? 0)))
    : null;

  return (
    <div data-overview="true" className="flex flex-col gap-3">
      <p data-strategy="true" className="efb-lede">
        This is a market-neutral equity book: long and short US stocks, rebuilt every
        21 sessions, with the market and sector factors hedged out so the P&amp;L comes
        from stock selection rather than from a market bet.
      </p>

      <ExceptionBanner state={state} lines={lines} />

      {/* The figures are one joined grid, not separate cards: at three columns it is
          two rows of three, ruled between every pair, and at one column it is a
          ledger read downwards. */}
      <div
        data-window="EFB / overview"
        className="efb-kpi-grid efb-window grid sm:grid-cols-2 lg:grid-cols-3"
      >
        <Kpi
          hook="nav"
          title="NAV"
          value={dollars(nav)}
          detail="the dollars the book is sized in"
          info={
            <>
              The account’s own equity at the latest read, in dollars. It moves when the
              book earns or loses and when cash moves, so every weight and cost is quoted
              against it. Example: the book that trades is 100% of NAV, which is why
              gross is the book and net is its long/short tilt.
            </>
          }
        />
        <Kpi
          hook="today"
          title={lastDate ? `Last close (${lastDate})` : "Last close"}
          value={bps(todayValue)}
          valueClass={pnlClass(todayValue)}
          detail={
            <>
              {lastDate ? `the ${lastDate} close` : "no attributed session"}
              {todayValue === null || nav === null ? null : (
                <>
                  {", "}
                  <span className={pnlClass(todayValue * nav)}>
                    {signedDollars(todayValue * nav)}
                  </span>
                  {" in dollars"}
                </>
              )}
            </>
          }
          info={
            <>
              The last attributed session’s total, in basis points of NAV, with the same
              number in dollars. It moves with the book’s return, so a quiet hold day is
              often a few bp and a rebalance day also carries its trading cost. Example:{" "}
              {latest?.pnl_total !== null && latest?.pnl_total !== undefined
                ? `on ${lastDate} the book made ${bps(latest.pnl_total)}, of which stock-specific was ${bps(
                    latest.pnl_idio,
                  )}.`
                : "no day is attributed yet."}
            </>
          }
        />
        <Kpi
          hook="since"
          title="P&L since go-live"
          value={bps(totalSince)}
          valueClass={pnlClass(totalSince)}
          detail={
            totalSince === null || nav === null
              ? "no cumulative figure"
              : `${signedDollars(totalSince * nav)} in dollars`
          }
          info={
            <>
              Everything the live book has earned since its first filled leg, split into
              the three parts below. It moves every session; the split says whether the
              month came from the hedge, from stock picking, or went to trading cost.
              Example: the split is the sum of the daily rows, so the three parts plus the
              small unexplained residual equal the total.
            </>
          }
        >
          <div className="mt-1 grid grid-cols-[auto_1fr_1fr] gap-x-2 text-[0.65rem] uppercase tracking-wide text-slate-400">
            <span>part</span>
            <span className="text-right">bp</span>
            <span className="text-right">dollars</span>
          </div>
          <dl data-since-split="true" className="grid grid-cols-[auto_1fr_1fr] gap-x-2 gap-y-0.5 text-xs">
            {[
              { label: "factor", value: cumulative?.pnl_factor ?? null },
              { label: "stock-specific", value: cumulative?.pnl_idio ?? null },
              { label: "cost", value: cumulative?.pnl_cost ?? null },
            ].map((row) => (
              <div key={row.label} className="contents">
                <dt className="text-slate-500">{row.label}</dt>
                <dd className={`text-right font-mono tabular-nums ${pnlClass(row.value)}`}>
                  {bps(row.value)}
                </dd>
                <dd className={`text-right font-mono tabular-nums ${pnlClass(row.value)}`}>
                  {row.value === null || nav === null ? "n/a" : signedDollars(row.value * nav)}
                </dd>
              </div>
            ))}
          </dl>
        </Kpi>
        {start ? (
          <Kpi
            hook="since-start"
            title={`P&L since ${dayShort(start)}`}
            value={sinceBp(since?.total)}
            valueClass={pnlClass((since?.total ?? 0) / 1e4)}
            detail={
              since === null
                ? "no attributed session on or after that close"
                : `${since.days} session${since.days === 1 ? "" : "s"}, ${signedDollars(
                    nav === null ? null : (since.total / 1e4) * nav,
                  )} in dollars`
            }
            info={
              <>
                The same daily attribution rows, added up from the chosen close rather
                than from the first live session. {startReason ? `The start is ${dayShort(start)}: ${startReason}. ` : ""}
                The four terms below add to the total before rounding, because the fourth is
                the rows&apos; own unexplained residual rather than anything derived here: each is
                printed to one decimal of a basis point, so the column can land up to 0.1 bp
                from the total.
                Example: over those {since?.days ?? 0} session(s) the book made{" "}
                {sinceBp(since?.total)}.
              </>
            }
          >
            <div className="mt-1 grid grid-cols-[auto_1fr] gap-x-2 text-[0.65rem] uppercase tracking-wide text-slate-400">
              <span>part</span>
              <span className="text-right">bp</span>
            </div>
            <dl data-since-start-split="true" className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-xs">
              {[
                { label: "factor", value: since?.factor ?? null },
                { label: "stock-specific", value: since?.idio ?? null },
                { label: "cost", value: since?.cost ?? null },
                { label: "unexplained", value: since?.unexplained ?? null },
              ].map((row) => (
                <div key={row.label} className="contents">
                  <dt className="text-slate-500">{row.label}</dt>
                  <dd className={`text-right font-mono tabular-nums ${pnlClass((row.value ?? 0) / 1e4)}`}>
                    {sinceBp(row.value)}
                  </dd>
                </div>
              ))}
            </dl>
          </Kpi>
        ) : null}
        <Kpi
          hook="drift"
          title="drift guard"
          info={
            <>
              The worst absolute factor exposure the book carries, as a share of NAV,
              against the guard’s 5% limit. It moves as prices and fills change the book’s
              shape; past the limit the next hold day re-hedges. Example:{" "}
              {monthly?.cadence_strip?.guard?.fired
                ? `on the last guard day the worst exposure went from ${percent(
                    monthly.cadence_strip.guard.worst_abs_exposure,
                  )} to ${percent(monthly.cadence_strip.guard.exposure_after)}.`
                : "a quiet hold day leaves it where the last rebalance put it."}
            </>
          }
        >
          <DriftGuard monthly={monthly} />
        </Kpi>
        <Kpi
          hook="cadence"
          title="cadence"
          info={
            <>
              The book is rebuilt every 21 sessions and left alone on the days between,
              unless the drift guard fires. The pill says which day this is and when the
              next rebuild lands. Example: this document is on {monthly?.cadence_strip?.day === "hold" || monthly?.cadence_strip?.day === "rebalance"
                ? `${monthly.cadence_strip.day === "hold" ? `hold day ${monthly.cadence_strip.sessions_since ?? 1} of ${monthly.cadence_strip.k ?? 21}` : "a rebalance day"}, with the next rebuild on ${dayShort(monthly.cadence_strip.next_rebalance)}`
                : "a daily cadence, so every close can resize the book"}.
            </>
          }
        >
          <div className="mt-1">
            <CadencePill monthly={monthly} />
          </div>
        </Kpi>
        <Kpi
          hook="run"
          title="last run"
          info={
            <>
              The state of the evening that wrote this document and when it wrote it, in
              New York time. It moves once a session; a stopped run leaves the previous
              close’s book on the page and the pill says so. Example: this document says{" "}
              {state.pill} and was written {written.at === null ? "at an unrecorded time" : etDateTime(written.at)}.
            </>
          }
        >
          <LastRun snapshot={snapshot} state={state} now={now} />
        </Kpi>
      </div>

      <section
        data-window="EFB / P&L since go-live"
        className="efb-window rounded border border-slate-200 bg-white px-3 py-2"
      >
        <Title
          title="cumulative P&L"
          info={
            <>
              Each solid line is the running total of one part of the P&L, in basis points
              of NAV, measured from the close before the first live session, so the first
              session is counted. The total is the sum of factor,
              stock-specific and cost. The two broken lines are references and are not
              parts of that sum: the S&P 500's own return{" "}
              <em>scaled to the book's volatility</em> (its daily standard deviation over
              the live sessions against the book's, x{spyVolScale(snapshot).toFixed(2)},
              printed in the legend), and cash at
              {" "}{(CASH_ANNUAL_RATE * 100).toFixed(2)}% a year, both over the same
              sessions. The scale is one factor for every panel on the page. Press the
              S&P's name in the legend to take the line off the picture and put it back;
              the axis refits to what is drawn. The dashed vertical marks are rebalance
              closes, and the one on the right is the next rebuild. Each line carries its
              latest value at its right end. Example: cost is{" "}
              {bps(cumulative?.pnl_cost)} since go-live, and the last session moved it{" "}
              {bps(latest?.pnl_cost)}.
            </>
          }
        />
        <CumulativeChart snapshot={snapshot} />
      </section>

      {/* The same picture from the chosen close: re-based to zero at the start, so the
          shape after the start is not dwarfed by the sessions before it. Kept beside
          the go-live line rather than replacing it, so the tab answers both. */}
      {start ? (
        <section
          data-window={`EFB / P&L since ${dayShort(start)}`}
          data-since-overview="true"
          className="efb-window rounded border border-slate-200 bg-white px-3 py-2"
        >
          <Title
            title={`cumulative P&L since ${dayShort(start)}`}
            info={
              <>
                The same running totals, started at the chosen close and re-based to zero
                there, so a week of hold days is not flattened by the month before it.
                Every line starts at zero on that close, so that session's own move is
                not counted: on the 11-23 close, 11-23's rally is before the window. The
                two broken lines are references, not parts of the total: the S&P 500 at
                the same volatility scale as the panel above (x
                {spyVolScale(snapshot).toFixed(2)}) and cash at
                {" "}{(CASH_ANNUAL_RATE * 100).toFixed(2)}% a year. The dashed vertical
                marks are rebalance closes since the start.
              </>
            }
          />
          <CumulativeChart snapshot={snapshot} since={start} />
        </section>
      ) : null}

      <div className="grid gap-3 lg:grid-cols-2">
        <section
          data-window="EFB / daily P&L"
          className="efb-window min-w-0 rounded border border-slate-200 bg-white px-3 py-2"
        >
          <Title
            title="daily P&L"
            info={
              <>
                One bar per attributed session, in basis points of NAV. Green is a
                positive day and rose a negative one; the bar’s height is the total, not a
                component. Example: the last session, {lastDate ?? "no day"}, was{" "}
                {bps(latest?.pnl_total)}.
              </>
            }
          />
          <DailyBars snapshot={snapshot} />
        </section>
        <section
          data-window="EFB / factor exposures"
          className="efb-window min-w-0 rounded border border-slate-200 bg-white px-3 py-2"
        >
          <Title
            title="factor exposures"
            info={
              <>
                One column per factor, largest first, growing up when the book is long the
                factor and down when it is short it. Grey is where the rebalance’s hedge
                left the exposure and blue is where the book carries it now. The two faint
                dashed lines are the 5% guard, so a column that reaches one is at the limit
                and a column near the middle is close to flat. The header names the worst
                exposure as a share of that limit. Example: the worst factor now is{" "}
                {percent(worstNow)}, against{" "}
                {percent(Math.max(0, ...exposureNow.map((row) => Math.abs(row.afterHedge))))}{" "}
                after the rebalance hedge.
              </>
            }
          />
          <ExposureBars snapshot={snapshot} />
        </section>
      </div>
    </div>
  );
}
