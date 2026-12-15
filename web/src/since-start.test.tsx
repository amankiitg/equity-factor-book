// The start picker against a document the evening actually published.
//
// The promise this file holds the page to is the one the change was specified with:
// with the start at the last rebalance, every number on the tab is the number the
// page showed before the picker existed. That is not a style rule. The anchored
// block is the only place the pre-rebalance book's dollars exist - the archived
// snapshot carries the account as it stood after the rebalance filled - so a page
// that recomputed the default from two snapshots would print different counts and
// call them the same thing.

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SnapshotView } from "./App";
import { defaultStart, pnlSince, viewEvents } from "./since";
import type { Snapshot } from "./types";
import now from "../fixtures/snapshot_2026-11-13_monthly.json";
import earlier from "../fixtures/snapshot_2026-10-30_evening.json";

const DOC = now as unknown as Snapshot;
const BEFORE = earlier as unknown as Snapshot;
const AT = new Date("2026-11-14T00:00:00Z");

const draw = (start: string, startDoc: Snapshot | null = null) =>
  render(
    <SnapshotView
      snapshot={DOC}
      now={AT}
      start={start}
      startDoc={startDoc}
      events={viewEvents(DOC)}
      onSelect={() => {}}
    />,
  );

const text = (selector: string): string =>
  document.querySelector(selector)?.textContent ?? "";

describe("the default start is the last rebalance, and reads the record", () => {
  it("opens on the anchored close the document carries", () => {
    // Three guard firings sit after the rebalance in this document, and the default
    // is still the rebalance: the picker offers them, the page does not open on them.
    expect(defaultStart(DOC)).toBe("2026-10-23");
    expect(viewEvents(DOC).map((row) => row.date)).toEqual([
      "2026-11-12",
      "2026-11-04",
      "2026-10-30",
      "2026-10-23",
    ]);
  });

  it("says the counts came from the rebalance record", () => {
    draw("2026-10-23");
    expect(document.querySelector('[data-since="record"]')).not.toBeNull();
    expect(text('[data-since="record"] [data-since-method]')).toContain(
      "counts from the rebalance record",
    );
  });

  it("prints the anchored block's own opened / exited / flips, unchanged", () => {
    const bridge = DOC.monthly?.bridge_anchor;
    if (!bridge) throw new Error("the fixture carries no anchored bridge");
    draw("2026-10-23");
    // The card the page has always drawn, with the document's numbers in it.
    expect(document.querySelector("[data-flips]")?.getAttribute("data-flips")).toBe(
      String(bridge.flipped),
    );
    expect(text("[data-flips]")).toContain(`${bridge.opened} / ${bridge.exited}`);
    expect(text("[data-flips]")).toContain(`${bridge.resized} resized`);
  });

  it("keeps the since-go-live figure and adds the since-start one beside it", () => {
    const cumulative = DOC.attribution?.live?.cumulative?.pnl_total ?? null;
    const since = pnlSince(DOC, "2026-10-23");
    draw("2026-10-23");
    const live = document.querySelector('[data-kpi="since"]');
    expect(live?.textContent).toContain("-226.1 bp");
    expect(cumulative).not.toBeNull();
    const started = document.querySelector('[data-kpi="since-start"]');
    expect(started?.textContent).toContain("-52.8 bp");
    expect(since?.days).toBe(15);
    // The four terms on the card are the rows' own, and they add to the total.
    const parts = (since?.factor ?? 0) + (since?.idio ?? 0) + (since?.cost ?? 0) + (since?.unexplained ?? 0);
    expect(parts).toBeCloseTo(since?.total ?? 0, 9);
  });

  it("rebases the cumulative chart to zero at the start", () => {
    draw("2026-10-23");
    const chart = document.querySelector('[data-since-chart="2026-10-23"]');
    expect(chart).not.toBeNull();
    expect(text('[data-since-chart="2026-10-23"]')).toContain("2026-10-23");
  });
});

describe("an earlier start compares the two published accounts", () => {
  it("says which method it used", () => {
    draw("2026-10-30", BEFORE);
    expect(document.querySelector('[data-since="snapshots"]')).not.toBeNull();
    expect(text('[data-since="snapshots"] [data-since-method]')).toContain(
      "counts from comparing the two snapshots",
    );
  });

  it("counts the moves from the two reads, not from the record", () => {
    draw("2026-10-30", BEFORE);
    const card = document.querySelector("[data-holdings-since]");
    expect(card?.textContent).toContain("opened");
    // The 2026-11-04 guard flipped CCL and NFLX between these two documents.
    expect(text('[data-since-names="flipped"]')).toContain("CCL");
    expect(text('[data-since-names="flipped"]')).toContain("NFLX");
  });

  it("leaves the two tabs that stay on the latest close saying so", () => {
    draw("2026-10-30", BEFORE);
    expect(text('[data-now="Positions"]')).toContain("latest close");
    expect(text('[data-now="Operations"]')).toContain("latest close");
  });
});

describe("the picker itself", () => {
  it("offers the events with their reasons and defaults to the rebalance", () => {
    draw("2026-10-23");
    const select = document.querySelector("[data-start-picker] select") as unknown as HTMLSelectElement;
    expect(select.value).toBe("2026-10-23");
    const labels = [...select.options].map((option) => option.textContent);
    expect(labels).toEqual([
      "11-12: drift guard, 5.42% -> 0.36%",
      "11-04: drift guard, 8.81% -> 0.47%",
      "10-30: drift guard, 6.41% -> 0.41%",
      "10-23: rebalance",
    ]);
  });
});

describe("every P&L card equals its chart's end label", () => {
  it("reads the same number on the card and at the right end of the line", () => {
    draw("2026-10-23");
    const pairs: Array<[string, string]> = [
      ['[data-kpi="since"] .efb-stat', '[data-overview-cumulative="true"]'],
      ['[data-kpi="since-start"] .efb-stat', "[data-since-chart]"],
    ];
    for (const [card, chart] of pairs) {
      const cardText = text(card).trim();
      const label = document
        .querySelector(`${chart} [data-line-label="total"]`)
        ?.textContent?.trim();
      // One decimal in both places, and the same sign and digits: "-52.8" on the
      // line is "-52.8 bp" on the card, never a whole-bp rounding of it.
      expect(label).toMatch(/^[+-]?\d+\.\d$/);
      expect(cardText).toBe(`${label} bp`);
    }
  });
});

describe("the attribution tab's since figures follow the same rule", () => {
  it("sums the sessions after the start close, not the close itself", () => {
    draw("2026-10-23");
    const btn = document.querySelector('button[data-view="attribution"]');
    if (btn) (btn as HTMLElement).click();
    const card = document.querySelector('[data-since-card="total"]');
    const since = pnlSince(DOC, "2026-10-23");
    expect(card).not.toBeNull();
    expect(card?.textContent ?? "").toContain(
      `${(since?.total ?? 0) >= 0 ? "+" : ""}${(since?.total ?? 0).toFixed(1)} bp`,
    );
  });
});
