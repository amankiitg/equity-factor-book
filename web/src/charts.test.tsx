// The overview charts, checked on the rendered document.
//
// The pictures are drawn by hand, so the rules that keep them readable are
// asserted here rather than left to a screenshot: every line is solid and thick
// enough to see, every bar is tall enough to read, the axis carries labels, and
// the exposure bars speak in sector names rather than in codes.

import { fireEvent, render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SnapshotView } from "./App";
import {
  CASH_ANNUAL_RATE,
  CumulativeChart,
  cumulativePoints,
  exposureRows,
  spyVolScale,
} from "./Overview";
import type { Snapshot } from "./types";
import served from "../fixtures/snapshot_2026-10-30_evening.json";

const SERVED = served as unknown as Snapshot;
const NOW = new Date("2026-10-30T23:30:00Z");

const chart = (): SVGElement => {
  render(<SnapshotView snapshot={SERVED} now={NOW} />);
  return document.querySelector("[data-overview-cumulative='true']") as SVGElement;
};

describe("the overview charts", () => {
  it("draws the book's four lines solid and the two references broken", () => {
    const svg = chart();
    const lines = Array.from(svg.querySelectorAll("[data-series]"));
    expect(lines.map((line) => line.getAttribute("data-series"))).toEqual([
      "total",
      "factor",
      "idio",
      "cost",
      "spy",
      "cash",
    ]);
    // The book's own terms are solid and at least two pixels: the page's own lines
    // come first and are the ones the reader is meant to compare against.
    for (const line of lines.slice(0, 4)) {
      expect(line.getAttribute("stroke-dasharray")).toBeNull();
      expect(Number(line.getAttribute("stroke-width"))).toBeGreaterThanOrEqual(2);
    }
    // The references are dashed and thinner, so they never read as part of the sum.
    for (const key of ["spy", "cash"]) {
      const line = svg.querySelector(`[data-series='${key}']`) as SVGElement;
      expect(line.getAttribute("stroke-dasharray")).toBeTruthy();
      expect(Number(line.getAttribute("stroke-width"))).toBeLessThan(2);
    }
    // Two references, two different dashes: they are told apart without colour.
    expect(
      new Set(
        ["spy", "cash"].map((key) =>
          svg.querySelector(`[data-series='${key}']`)?.getAttribute("stroke-dasharray"),
        ),
      ).size,
    ).toBe(2);
    const total = svg.querySelector("[data-series='total']") as SVGElement;
    expect(Number(total.getAttribute("stroke-width"))).toBe(2.5);
    const colors = lines.map((line) => line.getAttribute("stroke"));
    expect(new Set(colors).size).toBe(6);
  });

  it("builds the two references from the sessions, not from the book's own P&L", () => {
    const points = cumulativePoints(SERVED);
    const rows = [...(SERVED.attribution?.live?.daily ?? [])].sort((a, b) =>
      String(a.trade_date ?? "").localeCompare(String(b.trade_date ?? "")),
    );
    const scale = spyVolScale(SERVED);
    const last = points[points.length - 1];
    // The S&P line is the market's own return times the one volatility factor,
    // over the go-live panel's counted sessions: every live session, the first
    // included, because its zero is the close before that first session.
    const market = rows.reduce((sum, row) => sum + (row.market_return ?? 0), 0) * 1e4;
    expect(last.spy).toBeCloseTo(market * scale, 6);
    // Cash accrues the stated rate over the same sessions and nothing else.
    const cash = (rows.length * CASH_ANNUAL_RATE * 1e4) / 252;
    expect(last.cash).toBeCloseTo(cash, 6);
    // The go-live panel starts at zero on the close before the first live session,
    // so its first plotted point already carries that first session's move.
    expect(points[0].total).toBeCloseTo((rows[0].pnl_total ?? 0) * 1e4, 6);
    expect(points[0].spy).toBeCloseTo((rows[0].market_return ?? 0) * 1e4 * scale, 6);
    expect(points[0].cash).toBeCloseTo((CASH_ANNUAL_RATE * 1e4) / 252, 6);
    // And they are references: the total is still the attribution's own pnl_total
    // over the same window, so neither line is folded into it.
    const total = rows.reduce((sum, row) => sum + (row.pnl_total ?? 0), 0) * 1e4;
    expect(last.total).toBeCloseTo(total, 6);
  });

  it("ends the go-live panel at the P&L since go-live card", () => {
    render(<SnapshotView snapshot={SERVED} now={NOW} />);
    const card = document.querySelector("[data-kpi='since'] .efb-stat")?.textContent?.trim() ?? "";
    const label = document
      .querySelector("[data-overview-cumulative='true'] [data-line-label='total']")
      ?.textContent?.trim();
    const points = cumulativePoints(SERVED);
    const last = points[points.length - 1];
    // The label is the card's own number: same sum, printed rounded to whole bp.
    expect(label).toBe(`${last.total >= 0 ? "+" : ""}${last.total.toFixed(0)}`);
    const cardValue = Number(card.replace(/[^0-9.+-]/g, ""));
    expect(Number.isFinite(cardValue)).toBe(true);
    expect(Math.abs(Number(label) - cardValue)).toBeLessThanOrEqual(0.5);
    // And both are the attribution's own cumulative, so the first session is in.
    const cumulative = SERVED.attribution?.live?.cumulative?.pnl_total ?? 0;
    expect(last.total).toBeCloseTo(cumulative * 1e4, 6);
    expect(card).toBe(`${cumulative >= 0 ? "+" : ""}${(cumulative * 1e4).toFixed(1)} bp`);
  });

  it("scales the S&P by the book's own volatility, one factor for every panel", () => {
    const scale = spyVolScale(SERVED);
    expect(scale).toBeGreaterThan(0);
    expect(scale).toBeLessThan(1);
    // The legend prints the live factor, and the same factor is in both panels:
    // the since panel's S&P line is the go-live line's returns times the same scale.
    render(<SnapshotView snapshot={SERVED} now={NOW} />);
    const legend = document.querySelector("[data-legend='spy']");
    expect(legend?.textContent).toContain(
      `S&P 500, scaled to the book's volatility (x${scale.toFixed(2)})`,
    );
    const whole = cumulativePoints(SERVED);
    const since = cumulativePoints(SERVED, "2026-10-15");
    const ratio =
      (since[since.length - 1].spy - since[0].spy) /
      (whole[whole.length - 1].spy - whole[0].spy);
    const rows = (SERVED.attribution?.live?.daily ?? []).map((r) => r.trade_date).sort();
    const first = rows.findIndex((d) => String(d ?? "") >= "2026-10-15");
    // Both panels scale by the same factor, so the since window is exactly the
    // same slice of the go-live S&P line rather than being re-fitted to the window.
    const slice = cumulativePoints(SERVED).slice(first);
    expect(since[since.length - 1].spy - since[0].spy).toBeCloseTo(
      slice[slice.length - 1].spy - slice[0].spy,
      6,
    );
    expect(Number.isFinite(ratio)).toBe(true);
  });

  it("starts every line at zero on the since panel's first close", () => {
    const since = cumulativePoints(SERVED, "2026-10-15");
    expect(since[0].date).toBe("2026-10-15");
    for (const key of ["total", "factor", "idio", "cost", "spy", "cash"] as const) {
      expect(since[0][key]).toBe(0);
    }
  });

  it("hides the S&P from its legend entry and refits the axis to what is drawn", () => {
    // A book that barely moves against a steadily rising market of nearly constant
    // daily return, so the scaled S&P sets the top of the axis only while drawn.
    const dates = Array.from({ length: 12 }, (_, index) => `2026-01-${String(index + 5).padStart(2, "0")}`);
    const rows = dates.map((date, index) => ({
      trade_date: date,
      pnl_total: index % 2 === 0 ? 0.000002 : -0.000002,
      pnl_factor: 0,
      pnl_idio: 0,
      pnl_cost: 0,
      market_return: 0.01 + (index % 2 === 0 ? 0.00002 : -0.00002),
    }));
    const snapshot = {
      attribution: { live: { daily: rows } },
      monthly: {},
    } as unknown as Snapshot;
    render(<CumulativeChart snapshot={snapshot} />);
    const svg = () => document.querySelector("[data-overview-cumulative='true']") as SVGElement;
    const ticksBefore = Array.from(svg().querySelectorAll("[data-gridline]")).map((n) =>
      n.getAttribute("data-gridline"),
    );
    expect(svg().querySelector("[data-series='spy']")).toBeTruthy();
    fireEvent.click(document.querySelector("[data-legend-toggle='spy']") as Element);
    expect(svg().querySelector("[data-series='spy']")).toBeNull();
    expect(svg().querySelectorAll("[data-series]").length).toBe(5);
    expect(svg().querySelectorAll("[data-line-label]").length).toBe(5);
    const ticksAfter = Array.from(svg().querySelectorAll("[data-gridline]")).map((n) =>
      n.getAttribute("data-gridline"),
    );
    expect(ticksAfter).not.toEqual(ticksBefore);
    expect(ticksAfter.length).toBeLessThan(ticksBefore.length);
    fireEvent.click(document.querySelector("[data-legend-toggle='spy']") as Element);
    expect(svg().querySelector("[data-series='spy']")).toBeTruthy();
    expect(
      Array.from(svg().querySelectorAll("[data-gridline]")).map((n) =>
        n.getAttribute("data-gridline"),
      ),
    ).toEqual(ticksBefore);
  });

  it("labels each line at its right end with its latest value", () => {
    const svg = chart();
    const points = cumulativePoints(SERVED);
    const last = points[points.length - 1];
    const labels = Array.from(svg.querySelectorAll("[data-line-label]"));
    expect(labels.length).toBe(6);
    for (const label of labels) {
      const key = label.getAttribute("data-line-label") as
        | "total"
        | "factor"
        | "idio"
        | "cost"
        | "spy"
        | "cash";
      expect(label.textContent?.trim()).toBe(
        `${last[key] >= 0 ? "+" : ""}${last[key].toFixed(0)}`,
      );
      // Every label sits at the same place: the right end of the drawn line.
      expect(label.getAttribute("x")).toBe(labels[0].getAttribute("x"));
    }
  });

  it("puts the legend above the chart and a hover title on every session", () => {
    render(<SnapshotView snapshot={SERVED} now={NOW} />);
    const card = document.querySelector("[data-overview-cumulative='true']") as SVGElement;
    const legend = document.querySelector("[data-legend='total']");
    expect(legend).toBeTruthy();
    const position = legend ? legend.compareDocumentPosition(card) : 0;
    expect(position & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const hover = card.querySelectorAll("[data-hover-point]");
    expect(hover.length).toBe((SERVED.attribution?.live?.daily ?? []).length);
    for (const band of Array.from(hover)) {
      const title = band.querySelector("title")?.textContent ?? "";
      for (const word of ["total", "factor", "stock-specific", "cost"]) {
        expect(title).toContain(word);
      }
    }
  });

  it("draws four or five labelled gridlines plus a stronger zero line", () => {
    const svg = chart();
    const gridlines = Array.from(svg.querySelectorAll("[data-gridline]"));
    expect(gridlines.length).toBeGreaterThanOrEqual(4);
    expect(gridlines.length).toBeLessThanOrEqual(6);
    for (const line of gridlines) {
      expect((line.textContent ?? "").trim().length).toBeGreaterThan(0);
    }
    const zero = svg.querySelector("[data-zero-line]") as SVGElement;
    expect(Number(zero.getAttribute("stroke-width"))).toBeGreaterThan(1);
    expect(svg.querySelectorAll("[data-x-tick]").length).toBeGreaterThanOrEqual(3);
  });

  it("marks the 10-23 rebalance and the next one with labelled dashed lines", () => {
    const svg = chart();
    const past = svg.querySelector("[data-overview-rebalance='2026-10-23']") as SVGElement;
    expect(past).toBeTruthy();
    expect(past.textContent).toContain("rebalance 10-23");
    const next = svg.querySelector("[data-overview-rebalance='2026-11-23']") as SVGElement;
    expect(next).toBeTruthy();
    expect(next.getAttribute("data-rebalance-future")).toBe("true");
    expect(next.textContent).toContain("next rebalance 11-23");
    for (const mark of [past, next]) {
      expect(mark.querySelector("line")?.getAttribute("stroke-dasharray")).toBeTruthy();
    }
  });

  it("gives the daily bars the same hover title and a visible axis", () => {
    render(<SnapshotView snapshot={SERVED} now={NOW} />);
    const svg = document.querySelector("[data-overview-daily='true']") as SVGElement;
    const rows = SERVED.attribution?.live?.daily ?? [];
    const bars = Array.from(svg.querySelectorAll("[data-daily-bar]"));
    expect(bars.length).toBe(rows.length);
    for (const bar of bars) {
      const title = bar.querySelector("title")?.textContent ?? "";
      expect(title).toContain("total");
      expect(title).toContain("factor");
    }
    expect(svg.querySelectorAll("[data-gridline]").length).toBeGreaterThanOrEqual(4);
    expect(svg.querySelector("[data-zero-line]")).toBeTruthy();
  });

  it("names sectors in words, sorted by absolute size, as columns up and down", () => {
    render(<SnapshotView snapshot={SERVED} now={NOW} />);
    const svg = document.querySelector("[data-overview-exposures='true']") as SVGElement;
    const text = svg.textContent ?? "";
    expect(text).toContain("Energy");
    expect(text).toContain("Materials");
    expect(text).not.toMatch(/Sector \d+/);
    const order = Array.from(svg.querySelectorAll("[data-exposure-factor]")).map(
      (row) => row.getAttribute("data-exposure-factor") as string,
    );
    const expected = [...exposureRows(SERVED)]
      .sort(
        (a, b) =>
          Math.max(Math.abs(a.afterHedge), Math.abs(a.now ?? 0)) -
          Math.max(Math.abs(b.afterHedge), Math.abs(b.now ?? 0)),
      )
      .reverse()
      .map((row) => row.factor);
    expect(order).toEqual(expected);
    const bars = Array.from(svg.querySelectorAll("[data-exposure-series]"));
    expect(bars.length).toBeGreaterThan(10);
    // The columns are vertical: every one stands at least a pixel tall and is
    // wide enough to see, and every column grows from the zero line rather than
    // from the bottom of the frame.
    const zero = Number(
      (svg.querySelector("[data-zero-line]") as SVGElement).getAttribute("y1"),
    );
    for (const bar of bars) {
      const height = Number(bar.getAttribute("height"));
      const width = Number(bar.getAttribute("width"));
      const y = Number(bar.getAttribute("y"));
      expect(width).toBeGreaterThanOrEqual(3);
      expect(height).toBeGreaterThanOrEqual(1);
      // Every column is anchored on the zero line: a rising one ends at it and a
      // falling one starts there. A pixel of tolerance covers the clamp that keeps
      // a near-flat exposure visible.
      expect(y - 1.5 <= zero && zero <= y + height + 1.5).toBe(true);
    }
    expect(svg.querySelectorAll("[data-limit-band]").length).toBe(2);
    // Same frame as the daily chart beside it: one height for the pair.
    const daily = document.querySelector("[data-overview-daily='true']") as SVGElement;
    expect(svg.getAttribute("height")).toBe(daily.getAttribute("height"));
  });

  it("heads the exposure chart with the worst exposure against the 5% limit", () => {
    render(<SnapshotView snapshot={SERVED} now={NOW} />);
    const header = document.querySelector("[data-exposure-header='true']")?.textContent ?? "";
    expect(header).toContain("worst exposure");
    expect(header).toContain("of the 5% limit");
    expect(header).toMatch(/\d/);
  });
});
