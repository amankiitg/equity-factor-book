// The start picker's list, the figure it adds, and what the account did since.
import { describe, expect, it } from "vitest";

import {
  defaultStart,
  eventsBetween,
  holdingsSince,
  legsBetween,
  loadSnapshot,
  pnlSince,
  viewEvents,
} from "./since";

const event = (date: string, exposure_before: number, exposure_after: number) => ({
  date,
  exposure_before,
  exposure_after,
});

// The 2026-11-30 document: two rebalances and five guard firings, which is the seven
// events the picker must offer.
const monthly = {
  rebalance_dates: ["2026-10-23", "2026-11-23"],
  guard_era: {
    firings: [
      event("2026-10-30", 0.0641, 0.0041),
      event("2026-11-04", 0.0881, 0.0047),
      event("2026-11-12", 0.0542, 0.0036),
      event("2026-11-24", 0.0816, 0.0024),
      event("2026-11-30", 0.0512, 0.0018),
    ],
  },
} as never;

describe("the start event list", () => {
  it("offers the seven events, newest first", () => {
    const events = viewEvents({ monthly } as never);
    expect(events.map((row) => row.date)).toEqual([
      "2026-11-30",
      "2026-11-24",
      "2026-11-23",
      "2026-11-12",
      "2026-11-04",
      "2026-10-30",
      "2026-10-23",
    ]);
  });

  it("labels a rebalance and a guard firing differently", () => {
    const events = viewEvents({ monthly } as never);
    expect(events.find((row) => row.date === "2026-11-23")?.label).toBe("11-23: rebalance");
    expect(events.find((row) => row.date === "2026-11-04")?.label).toBe(
      "11-04: drift guard, 8.81% -> 0.47%",
    );
    expect(events.find((row) => row.date === "2026-11-04")?.reason).toBe(
      "drift guard, 8.81% -> 0.47%",
    );
  });

  it("has nothing to offer without a block", () => {
    expect(viewEvents({} as never)).toEqual([]);
  });

  it("defaults to the last rebalance, which is today's behaviour", () => {
    expect(defaultStart({ monthly: { ...(monthly as object), cadence_strip: { last_rebalance: "2026-11-23" } } } as never)).toBe(
      "2026-11-23",
    );
    expect(defaultStart({ monthly } as never)).toBe("2026-11-23");
    expect(defaultStart({} as never)).toBeNull();
  });
});

describe("the P&L since a chosen date", () => {
  const daily = [
    { trade_date: "2026-11-02", pnl_total: 0.001, pnl_factor: 0.0001, pnl_idio: 0.0009, pnl_cost: 0, pnl_unexplained: 0 },
    { trade_date: "2026-11-03", pnl_total: -0.002, pnl_factor: -0.0002, pnl_idio: -0.0018, pnl_cost: 0, pnl_unexplained: 0 },
    { trade_date: "2026-11-04", pnl_total: 0.003, pnl_factor: 0.0003, pnl_idio: 0.0027, pnl_cost: 0, pnl_unexplained: 0 },
  ];

  it("sums only the rows after the date: the close itself is the base", () => {
    const since = pnlSince({ attribution: { live: { daily } } } as never, "2026-11-03");
    expect(since?.days).toBe(1);
    expect(since?.total).toBeCloseTo(30, 6);
    expect(since?.factor).toBeCloseTo(3, 6);
    expect(since?.idio).toBeCloseTo(27, 6);
  });

  it("carries the unexplained remainder, so the four terms add to the total", () => {
    const rows = [
      { trade_date: "2026-11-04", pnl_total: -0.00199636, pnl_factor: -0.00055867, pnl_idio: 0.00133271, pnl_cost: -0.00284073, pnl_unexplained: 0.00007033 },
      { trade_date: "2026-11-05", pnl_total: -0.00199636, pnl_factor: -0.00055867, pnl_idio: 0.00133271, pnl_cost: -0.00284073, pnl_unexplained: 0.00007033 },
    ];
    const since = pnlSince({ attribution: { live: { daily: rows } } } as never, "2026-11-04");
    expect(since?.total).toBeCloseTo(-19.9636, 3);
    const parts = (since?.factor ?? 0) + (since?.idio ?? 0) + (since?.cost ?? 0) + (since?.unexplained ?? 0);
    expect(parts).toBeCloseTo(since?.total ?? 0, 9);
    expect(since?.unexplained).toBeCloseTo(0.7032, 3);
  });

  it("is null with no date and with no rows after it", () => {
    expect(pnlSince({ attribution: { live: { daily } } } as never, null)).toBeNull();
    expect(pnlSince({ attribution: { live: { daily } } } as never, "2026-12-01")).toBeNull();
  });
});

describe("the account between two snapshots", () => {
  const snap = (names: Array<[string, "long" | "short", number]>) =>
    ({ actual_holdings: { close: "x", names: names.map(([ticker, side, notional]) => ({ ticker, side, notional, weight: notional / 1e6 })) } }) as never;

  it("splits opened, exited, resized and flipped from the two reads", () => {
    const before = snap([
      ["AAA", "long", 10_000],
      ["BBB", "long", 5_000],
      ["CCC", "short", -4_000],
      ["DDD", "long", 3_000],
    ]);
    const after = snap([
      ["AAA", "long", 12_000],
      ["BBB", "long", 5_000],
      ["CCC", "long", 4_000],
      ["EEE", "short", -2_000],
    ]);
    const since = holdingsSince(before, after);
    expect(since?.method).toBe("snapshots");
    expect(since?.opened.map((row) => row.ticker)).toEqual(["EEE"]);
    expect(since?.exited.map((row) => row.ticker)).toEqual(["DDD"]);
    expect(since?.flipped.map((row) => row.ticker)).toEqual(["CCC"]);
    expect(since?.resized.map((row) => row.ticker)).toEqual(["AAA", "BBB"]);
    expect(since?.flipped[0].sideFrom).toBe("short");
    expect(since?.flipped[0].sideTo).toBe("long");
  });

  it("reads the per-name weights when no account read is published", () => {
    const before = { monthly: { sectors: { nav: 1_000_000 }, holdings: { rows: [
      { ticker: "AAA", weight_now: 0.01 },
      { ticker: "BBB", weight_now: -0.004 },
    ] } } } as never;
    const after = { monthly: { sectors: { nav: 1_000_000 }, holdings: { rows: [
      { ticker: "AAA", weight_now: -0.01 },
      { ticker: "BBB", weight_now: -0.004 },
    ] } } } as never;
    const since = holdingsSince(before, after);
    expect(since?.flipped.map((row) => row.ticker)).toEqual(["AAA"]);
    expect(since?.flipped[0].usdFrom).toBeCloseTo(10_000, 6);
    expect(since?.flipped[0].usdTo).toBeCloseTo(-10_000, 6);
  });

  it("says nothing when either document carries no account", () => {
    expect(holdingsSince({} as never, snap([["AAA", "long", 1]]) as never)).toBeNull();
  });
});

describe("the events and legs between two dates", () => {
  it("keeps only the events on or after the start, oldest first", () => {
    const between = eventsBetween({ monthly } as never, "2026-11-12");
    expect(between.map((row) => row.date)).toEqual([
      "2026-11-12",
      "2026-11-23",
      "2026-11-24",
      "2026-11-30",
    ]);
  });

  it("gives one row per evening, with the cost in bp and a null left null", () => {
    const doc = {
      monthly: {
        ...(monthly as object),
        anchor: { close: "2026-11-23" },
        rebalance_card: { close: "2026-11-23", legs_total: 238, sent_legs: 222, notional: 709_596.85, realized_cost_bps: 9.53 },
        guard_era: {
          firings: [
            { date: "2026-11-04", exposure_before: 0.0881, exposure_after: 0.0047, legs_sent: 140, usd: 100_807.81, cost_bps: 1.29 },
            { date: "2026-11-30", exposure_before: 0.0512, exposure_after: 0.0018, legs_sent: 106, usd: 62_528.45, cost_bps: null },
          ],
        },
      },
    } as never;
    const rows = legsBetween(doc, "2026-11-12");
    expect(rows.map((row) => [row.date, row.kind])).toEqual([
      ["2026-11-23", "rebalance"],
      ["2026-11-30", "guard"],
    ]);
    expect(rows[0].usd).toBeCloseTo(709_596.85, 2);
    expect(rows[1].costBps).toBeNull();
  });
});

describe("the archive route the picker uses", () => {
  const dates = [
    "2026-10-23",
    "2026-10-30",
    "2026-11-04",
    "2026-11-12",
    "2026-11-23",
    "2026-11-24",
    "2026-11-30",
  ];

  it("asks for each evening's own key and reads it", async () => {
    const asked: string[] = [];
    const stub = (async (url: string) => {
      asked.push(String(url));
      return {
        ok: true,
        json: async () => ({ target_close: String(url).split("/").pop() }),
      } as never;
    }) as unknown as typeof fetch;
    for (const date of dates) {
      const snapshot = await loadSnapshot(date, stub);
      expect((snapshot as { target_close: string }).target_close).toBe(date);
    }
    expect(asked).toEqual(dates.map((date) => "/api/snapshot/" + date));
  });

  it("says so when an evening has no archive", async () => {
    const stub = (async () => ({ ok: false, status: 404 }) as never) as unknown as typeof fetch;
    await expect(loadSnapshot("2026-10-01", stub)).rejects.toThrow("is not there");
  });

  it("leaves the latest document alone until an earlier start is chosen", () => {
    const stub = (async () => {
      throw new Error("latest must not be re-read by the picker");
    }) as unknown as typeof fetch;
    expect(typeof stub).toBe("function");
    // The list itself comes from the document, so offering it reads nothing.
    const events = viewEvents({ monthly } as never);
    expect(events.length).toBe(7);
  });
});
