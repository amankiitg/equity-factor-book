// Viewing the book as of an earlier evening.
//
// Every evening writes latest.json and its own archived copy, snapshots/<close>.json.
// The list is derived from the document rather than typed in: the rebalance dates it
// carries and the drift guard firings its history records. Choosing one loads that
// evening's archive from the read-only route and the page renders it unchanged, with
// a banner that says it is not the latest.

import type { MonthlyBlock, Snapshot } from "./types";

export interface ViewEvent {
  date: string;
  kind: "rebalance" | "guard";
  /** What the picker says: "11-23: rebalance", "11-04: drift guard, 8.81% -> 0.47%". */
  label: string;
}

const short = (date: string): string => date.slice(5);

/** The compact percent the guard's own line uses: one decimal, no trailing zero. */
function guardNet(before: number | null | undefined, after: number | null | undefined): string {
  const pct = (value: number | null | undefined): string =>
    value === null || value === undefined ? "?" : (value * 100).toFixed(2).replace(/\.?0+$/, "") + "%";
  return pct(before) + " -> " + pct(after);
}

/**
 * Every event the picker offers, newest first, from the snapshot alone.
 *
 * A rebalance and a guard firing can land on the same close (the 2026-11-30 guard is
 * not a rebalance, but the rule holds for the day it is): the union is keyed by date,
 * and a rebalance wins the label because it is the larger fact.
 */
export function viewEvents(snapshot?: Snapshot | null): ViewEvent[] {
  const monthly: MonthlyBlock | null | undefined = snapshot?.monthly;
  const byDate = new Map<string, ViewEvent>();
  for (const date of monthly?.rebalance_dates ?? []) {
    if (date) byDate.set(date, { date, kind: "rebalance", label: short(date) + ": rebalance" });
  }
  const firings = monthly?.guard_era?.firings ?? monthly?.since_anchor?.guard_history ?? [];
  for (const firing of firings) {
    const date = firing?.date ?? null;
    if (!date || byDate.has(date)) continue;
    byDate.set(date, {
      date,
      kind: "guard",
      label:
        short(date) + ": drift guard, " + guardNet(firing.exposure_before, firing.exposure_after),
    });
  }
  return [...byDate.values()].sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));
}

/** The archived snapshot for one evening, from the read-only route. */
export async function loadSnapshot(date: string, fetchImpl: typeof fetch = fetch): Promise<Snapshot> {
  const response = await fetchImpl("/api/snapshot/" + date);
  if (!response.ok) throw new Error("the archived snapshot for " + date + " is not there");
  return (await response.json()) as Snapshot;
}

export interface SincePnl {
  days: number;
  total: number;
  factor: number;
  idio: number;
  cost: number;
}

/**
 * The P&L from a chosen date to the document's last row, in bp of NAV.
 *
 * Re-summed in the browser from the daily attribution rows: no server-side number is
 * added, so the figure cannot disagree with the days under it.
 */
export function pnlSince(snapshot?: Snapshot | null, date?: string | null): SincePnl | null {
  if (!date) return null;
  const rows = (snapshot?.attribution?.live?.daily ?? []).filter(
    (row) => String(row.trade_date ?? "").slice(0, 10) >= date,
  );
  if (!rows.length) return null;
  const sum = (pick: (row: (typeof rows)[number]) => number | null | undefined): number =>
    rows.reduce((total, row) => total + (pick(row) ?? 0), 0) * 1e4;
  return {
    days: rows.length,
    total: sum((row) => row.pnl_total),
    factor: sum((row) => row.pnl_factor),
    idio: sum((row) => row.pnl_idio),
    cost: sum((row) => row.pnl_cost),
  };
}
