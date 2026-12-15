// The start date: every rebalance and guard firing, and what the book has done
// since one of them.
//
// The page always renders the latest document. Choosing a start does not swap a
// document out, as the old "view as of" mode did; it adds a second reading of the
// same published rows: the P&L re-summed from the start, the account compared with
// the account at the start, and the legs that went in between. Nothing here asks a
// server to compute a number. The daily attribution rows, the two account reads and
// the monthly record are all already in the documents the page holds.
//
// Every evening also writes its own archived copy, snapshots/<close>.json, served by
// /api/snapshot/<date>. The list of starts is derived from the document rather than
// typed in: the rebalance dates it carries and the drift guard firings its history
// records.

import type { AttributionDay, Snapshot } from "./types";

export interface ViewEvent {
  date: string;
  kind: "rebalance" | "guard";
  /** What the picker says: "11-23: rebalance", "11-04: drift guard, 8.81% -> 0.47%". */
  label: string;
  /** The same fact without the date, for a heading that already says the date. */
  reason: string;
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
  const monthly = snapshot?.monthly;
  const byDate = new Map<string, ViewEvent>();
  for (const date of monthly?.rebalance_dates ?? []) {
    if (!date) continue;
    const reason = "rebalance";
    byDate.set(date, { date, kind: "rebalance", label: short(date) + ": " + reason, reason });
  }
  const firings = monthly?.guard_era?.firings ?? monthly?.since_anchor?.guard_history ?? [];
  for (const firing of firings) {
    const date = firing?.date ?? null;
    if (!date || byDate.has(date)) continue;
    const reason = "drift guard, " + guardNet(firing.exposure_before, firing.exposure_after);
    byDate.set(date, { date, kind: "guard", label: short(date) + ": " + reason, reason });
  }
  return [...byDate.values()].sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));
}

/** The rebalance the page measures from when nothing else is chosen. */
export function defaultStart(snapshot?: Snapshot | null): string | null {
  const monthly = snapshot?.monthly;
  const strip = monthly?.cadence_strip?.last_rebalance ?? null;
  if (strip) return strip;
  const dates = (monthly?.rebalance_dates ?? []).filter(Boolean);
  return dates.length ? dates[dates.length - 1] : null;
}

/** The archived snapshot for one evening, from the read-only route. */
export async function loadSnapshot(date: string, fetchImpl: typeof fetch = fetch): Promise<Snapshot> {
  const response = await fetchImpl("/api/snapshot/" + date);
  if (!response.ok) throw new Error("the archived snapshot for " + date + " is not there");
  return (await response.json()) as Snapshot;
}

export interface SincePnl {
  days: number;
  from: string | null;
  to: string | null;
  /** All four terms in bp of NAV, so they add to `total` exactly. */
  total: number;
  factor: number;
  idio: number;
  cost: number;
  unexplained: number;
}

/**
 * The daily rows after a date, oldest first.
 *
 * The close `date` is the base the chart starts from, so its own session is not
 * counted: the first counted session is the next one. That is the same rule the
 * cumulative chart draws (each line starts at 0 on the close before its first
 * counted session), so the card and the chart's end label are the same number.
 */
export function sinceRows(snapshot?: Snapshot | null, date?: string | null): AttributionDay[] {
  if (!date) return [];
  return [...(snapshot?.attribution?.live?.daily ?? [])]
    .filter((row) => String(row.trade_date ?? "").slice(0, 10) > date)
    .sort((a, b) => String(a.trade_date ?? "").localeCompare(String(b.trade_date ?? "")));
}

/**
 * The P&L from a chosen date to the document's last row, in bp of NAV.
 *
 * Re-summed in the browser from the daily attribution rows: no server-side number is
 * added, so the figure cannot disagree with the days under it. The fourth term is the
 * rows' own unexplained residual, summed rather than derived, so the four terms add
 * to the total by construction and the page never shows a split that does not.
 */
export function pnlSince(snapshot?: Snapshot | null, date?: string | null): SincePnl | null {
  const rows = sinceRows(snapshot, date);
  if (!rows.length) return null;
  const sum = (pick: (row: AttributionDay) => number | null | undefined): number =>
    rows.reduce((total, row) => total + (pick(row) ?? 0), 0) * 1e4;
  return {
    days: rows.length,
    from: String(rows[0].trade_date ?? "").slice(0, 10) || null,
    to: String(rows[rows.length - 1].trade_date ?? "").slice(0, 10) || null,
    total: sum((row) => row.pnl_total),
    factor: sum((row) => row.pnl_factor),
    idio: sum((row) => row.pnl_idio),
    cost: sum((row) => row.pnl_cost),
    unexplained: sum((row) => row.pnl_unexplained),
  };
}

/** The NAV the weights are quoted against: the sectors block's, else gross / gross. */
export function navOf(snapshot?: Snapshot | null): number | null {
  const sectors = snapshot?.monthly?.sectors?.nav ?? null;
  if (sectors) return sectors;
  const gross = snapshot?.book?.gross ?? null;
  const notional = snapshot?.book?.gross_notional ?? null;
  return gross && notional ? notional / gross : null;
}

/** One name's place in an account read: which side it is on, and how many dollars. */
export interface BookLine {
  ticker: string;
  side: string | null;
  usd: number | null;
  weight: number | null;
}

export type AccountBook = Map<string, BookLine>;

/**
 * The account's book in one document: the evening's own read when it published one,
 * and otherwise the per-name weights the anchored block carries.
 *
 * The two are not the same object and the page says which it used. `actual_holdings`
 * is what the broker answered; `monthly.holdings` is the account as the anchored
 * panels measured it. A document written before either existed yields null, and the
 * comparison says so rather than drawing an empty table.
 */
export function accountBook(snapshot?: Snapshot | null): AccountBook | null {
  const book: AccountBook = new Map();
  const holdings = snapshot?.actual_holdings ?? null;
  for (const name of holdings?.names ?? []) {
    const ticker = String(name.ticker ?? "").trim().toUpperCase();
    if (!ticker) continue;
    book.set(ticker, {
      ticker,
      side: name.side ?? null,
      usd: name.notional ?? null,
      weight: name.weight ?? null,
    });
  }
  if (book.size) return book;
  const nav = navOf(snapshot);
  for (const row of snapshot?.monthly?.holdings?.rows ?? []) {
    const ticker = String(row.ticker ?? "").trim().toUpperCase();
    if (!ticker) continue;
    const weight = row.weight_now ?? null;
    if (weight === null || Math.abs(weight) < 1e-12) continue;
    book.set(ticker, {
      ticker,
      side: weight > 0 ? "long" : "short",
      usd: nav === null ? null : weight * nav,
      weight,
    });
  }
  return book.size ? book : null;
}

/** Whether a read holds this name at all: a converted-away position is not a holding. */
const holds = (line: BookLine | undefined): boolean => {
  if (!line) return false;
  if (line.usd !== null) return Math.abs(line.usd) > 0.5;
  return line.weight !== null && Math.abs(line.weight) > 1e-12;
};

export interface HoldingMove {
  ticker: string;
  sideFrom: string | null;
  sideTo: string | null;
  usdFrom: number | null;
  usdTo: number | null;
}

export interface SinceHoldings {
  /** "snapshots": the two account reads compared. "record": the anchored block's own. */
  method: "snapshots" | "record";
  startClose: string | null;
  nowClose: string | null;
  opened: HoldingMove[];
  exited: HoldingMove[];
  resized: HoldingMove[];
  flipped: HoldingMove[];
  /** Names the two reads disagree about in neither direction, for the sentence. */
  heldBoth: number;
}

const bySize = (a: HoldingMove, b: HoldingMove): number =>
  Math.abs(b.usdTo ?? b.usdFrom ?? 0) - Math.abs(a.usdTo ?? a.usdFrom ?? 0);

/**
 * What the account did between two published reads.
 *
 * Opened, exited, resized and flipped are decided name by name from the two books,
 * and the side change is read from the read rather than from a manifest: a name the
 * guard took from long to short is a flip here whether a rebalance or a guard did it.
 * Dollars are the position's own on each side, so a resized name's figure is the
 * change in size rather than its weight.
 */
export function holdingsSince(
  start: Snapshot | null | undefined,
  now: Snapshot | null | undefined,
): SinceHoldings | null {
  const before = accountBook(start);
  const after = accountBook(now);
  if (!before || !after) return null;
  const opened: HoldingMove[] = [];
  const exited: HoldingMove[] = [];
  const resized: HoldingMove[] = [];
  const flipped: HoldingMove[] = [];
  let heldBoth = 0;
  for (const line of after.values()) {
    const was = before.get(line.ticker);
    const move: HoldingMove = {
      ticker: line.ticker,
      sideFrom: was?.side ?? null,
      sideTo: line.side ?? null,
      usdFrom: was?.usd ?? null,
      usdTo: line.usd ?? null,
    };
    if (!holds(was)) {
      if (holds(line)) opened.push(move);
      continue;
    }
    if (!holds(line)) continue;
    heldBoth += 1;
    if (was && was.side && line.side && was.side !== line.side) flipped.push(move);
    else resized.push(move);
  }
  for (const line of before.values()) {
    if (!holds(line) || holds(after.get(line.ticker))) continue;
    exited.push({
      ticker: line.ticker,
      sideFrom: line.side ?? null,
      sideTo: null,
      usdFrom: line.usd ?? null,
      usdTo: null,
    });
  }
  return {
    method: "snapshots",
    startClose: (start?.actual_holdings?.close ?? start?.target_close ?? null)?.slice(0, 10) ?? null,
    nowClose: (now?.actual_holdings?.close ?? now?.target_close ?? null)?.slice(0, 10) ?? null,
    opened: opened.sort(bySize),
    exited: exited.sort(bySize),
    resized: resized.sort(bySize),
    flipped: flipped.sort(bySize),
    heldBoth,
  };
}

/** Every event in [start, now], oldest first, as the cards are drawn. */
export function eventsBetween(snapshot?: Snapshot | null, start?: string | null): ViewEvent[] {
  if (!start) return [];
  return viewEvents(snapshot)
    .filter((row) => row.date >= start)
    .sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
}

export interface LegRow {
  date: string;
  kind: "rebalance" | "guard";
  reason: string;
  /** Legs the evening meant to send, and how many of those the broker took. */
  legs: number | null;
  sent: number | null;
  usd: number | null;
  /** bp of NAV, as that evening measured it. Null when the store had no fills for it. */
  costBps: number | null;
}

/**
 * The legs that went between two dates, one row per event that sent any.
 *
 * The last rebalance's own legs are in the anchored record and the earlier evenings'
 * are in the guard's history, so the two sources are read side by side rather than
 * added up twice. Costs stay in bp of NAV: each evening measured its own against its
 * own NAV, so the figures are shown as each evening published them and never summed.
 */
export function legsBetween(snapshot?: Snapshot | null, start?: string | null): LegRow[] {
  if (!start) return [];
  const monthly = snapshot?.monthly;
  const rows: LegRow[] = [];
  const firings = monthly?.guard_era?.firings ?? monthly?.since_anchor?.guard_history ?? [];
  for (const firing of firings) {
    const date = firing?.date ?? null;
    if (!date || date < start) continue;
    rows.push({
      date,
      kind: "guard",
      reason: "drift guard",
      legs: firing.legs_wanted ?? firing.legs_sent ?? null,
      sent: firing.legs_sent ?? null,
      usd: firing.usd ?? null,
      costBps: firing.cost_bps ?? null,
    });
  }
  const card = monthly?.rebalance_card ?? null;
  const anchor = monthly?.anchor?.close ?? monthly?.cadence_strip?.last_rebalance ?? null;
  if (card && anchor && anchor >= start) {
    rows.push({
      date: anchor,
      kind: "rebalance",
      reason: "rebalance",
      legs: card.legs_total ?? null,
      sent: card.sent_legs ?? null,
      usd: card.notional ?? null,
      costBps: card.realized_cost_bps ?? null,
    });
  }
  return rows.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
}
