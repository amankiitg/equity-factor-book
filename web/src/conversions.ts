// A converted name is a record, not a position.
//
// The document is written once an evening, and a corporate action lands between two
// of them: KVUE became KMB on 2026-11-25, the account read says so, and the row
// still said "owed, cannot be traded" because that is what the note said when it was
// written. These rules read the account instead, so the page is right on the first
// document after the conversion rather than the one after the next.

import type { MonthlyBlock, MonthlyHoldingRow, Snapshot } from "./types";

const CONVERTED: Record<string, { into: string; on: string }> = {
  KVUE: { into: "KMB", on: "2026-11-25" },
};

/**
 * The monthly holdings rows with conversions applied.
 *
 * A retired name the account no longer holds, on a read at or after its conversion,
 * reads "converted to <buyer> on <date>" and owes nothing. From the next rebalance
 * on, it is dropped: the table is about this rebalance and the name is no longer in
 * it. The refusal history keeps its own line, which this does not touch.
 */
export function holdingsRows(
  monthly?: MonthlyBlock | null,
  snapshot?: Snapshot | null,
): MonthlyHoldingRow[] {
  const rows = monthly?.holdings?.rows ?? [];
  const held = new Set((snapshot?.actual_holdings?.names ?? []).map((row) => row.ticker));
  // The account read's own date is the holdings' as_of; the monthly block's
  // account_read is the same session on the anchor.
  const read =
    snapshot?.actual_holdings?.as_of ??
    monthly?.anchor?.account_read ??
    monthly?.holdings?.as_of ??
    null;
  const anchor = monthly?.anchor?.close ?? monthly?.cadence_strip?.last_rebalance ?? null;
  const out: MonthlyHoldingRow[] = [];
  for (const row of rows) {
    const conversion = CONVERTED[row.ticker];
    // Held means either the account read names it or the block gives it a weight;
    // the row's own weight is enough when the caller has no snapshot to hand.
    const stillHeld = held.has(row.ticker) || Math.abs(row.weight_now ?? 0) > 0;
    if (conversion && read !== null && read >= conversion.on && !stillHeld) {
      if (anchor !== null && anchor >= conversion.on) continue;
      const since = `converted to ${conversion.into} on ${conversion.on}`;
      // Not retired any more: the shares became the buyer's, so the row is a record
      // of the conversion rather than a position the book cannot trade.
      out.push({
        ...row,
        owed: false,
        retired: false,
        since,
        note: since,
        since_label: `Converted ${conversion.on.slice(5)}`,
      });
      continue;
    }
    out.push(row);
  }
  return out;
}
