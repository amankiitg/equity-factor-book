// The conversion rules, as the page applies them.
import { describe, expect, it } from "vitest";

import { holdingsRows } from "./conversions";

const kvue = {
  ticker: "KVUE",
  since: "retired (acquired by KMB), owed, cannot be traded",
  since_kind: "retired",
  since_date: "2026-11-23",
  weight_now: 0,
  weight_target: 0,
  gap_weight: 0,
  gap_usd: 0,
  tonight: null,
  retired: true,
  owed: true,
  note: "retired (acquired by KMB), owed, cannot be traded",
};

const monthly = (anchor: string) =>
  ({
    anchor: { close: anchor, day: "rebalance", account_read: null },
    holdings: { anchor, as_of: "2026-11-30", rows: [kvue] },
  }) as never;

const snapshot = (tickers: string[], read = "2026-11-30") =>
  ({
    actual_holdings: {
      as_of: read,
      names: tickers.map((ticker) => ({ ticker, notional: 1, weight: 0.01, side: "long" })),
    },
  }) as never;

describe("a converted holding", () => {
  it("reads converted, and owes nothing, once the account no longer holds it", () => {
    const [row] = holdingsRows(monthly("2026-11-23"), snapshot(["KMB"]));
    expect(row.since).toBe("converted to KMB on 2026-11-25");
    expect(row.owed).toBe(false);
  });

  it("leaves the row alone while the account still holds the old shares", () => {
    const [row] = holdingsRows(monthly("2026-11-23"), snapshot(["KVUE"]));
    expect(row.owed).toBe(true);
    expect(row.since).toBe("retired (acquired by KMB), owed, cannot be traded");
  });

  it("leaves the row alone before the conversion has happened", () => {
    const [row] = holdingsRows(monthly("2026-11-23"), snapshot(["KMB"], "2026-11-24"));
    expect(row.owed).toBe(true);
  });

  it("drops the row from the table once the rebalance is past the conversion", () => {
    expect(holdingsRows(monthly("2026-12-23"), snapshot(["KMB"]))).toEqual([]);
  });
});
