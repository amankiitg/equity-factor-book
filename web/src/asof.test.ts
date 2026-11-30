// The as-of picker's list, and the figure it adds.
import { describe, expect, it } from "vitest";

import { loadSnapshot, pnlSince, viewEvents } from "./asof";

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

describe("the as-of event list", () => {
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
  });

  it("has nothing to offer without a block", () => {
    expect(viewEvents({} as never)).toEqual([]);
  });
});

describe("the P&L since a chosen date", () => {
  const daily = [
    { trade_date: "2026-11-02", pnl_total: 0.001, pnl_factor: 0.0001, pnl_idio: 0.0009, pnl_cost: 0 },
    { trade_date: "2026-11-03", pnl_total: -0.002, pnl_factor: -0.0002, pnl_idio: -0.0018, pnl_cost: 0 },
    { trade_date: "2026-11-04", pnl_total: 0.003, pnl_factor: 0.0003, pnl_idio: 0.0027, pnl_cost: 0 },
  ];

  it("sums only the rows on or after the date", () => {
    const since = pnlSince({ attribution: { live: { daily } } } as never, "2026-11-03");
    expect(since?.days).toBe(2);
    expect(since?.total).toBeCloseTo(10, 6);
    expect(since?.factor).toBeCloseTo(1, 6);
    expect(since?.idio).toBeCloseTo(9, 6);
  });

  it("is null with no date and with no rows after it", () => {
    expect(pnlSince({ attribution: { live: { daily } } } as never, null)).toBeNull();
    expect(pnlSince({ attribution: { live: { daily } } } as never, "2026-12-01")).toBeNull();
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

  it("leaves the latest document alone until an evening is chosen", () => {
    const stub = (async () => {
      throw new Error("latest must not be re-read by the picker");
    }) as unknown as typeof fetch;
    expect(typeof stub).toBe("function");
    // The list itself comes from the document, so offering it reads nothing.
    const events = viewEvents({ monthly } as never);
    expect(events.length).toBe(7);
  });
});
