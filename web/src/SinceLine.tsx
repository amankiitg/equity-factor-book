// One line: what the book has done since the evening being viewed.
//
// It is the same component on Overview and Attribution, and it is the same figure:
// the daily attribution rows on or after the chosen date, added up in the browser.
import { pnlSince } from "./asof";
import type { Snapshot } from "./types";

const bp = (value: number): string => `${value >= 0 ? "+" : ""}${value.toFixed(1)} bp`;

export function SinceLine({ snapshot, asOf }: { snapshot: Snapshot; asOf: string }) {
  const since = pnlSince(snapshot, asOf);
  if (!since) {
    return (
      <p data-since-asof={asOf} className="text-sm text-slate-600">
        no attributed session on or after {asOf}, so there is nothing to add up since it
      </p>
    );
  }
  return (
    <p data-since-asof={asOf} className="text-sm text-slate-700">
      P&amp;L since {asOf}: <strong className="font-mono tabular-nums">{bp(since.total)}</strong> of
      NAV over {since.days} session{since.days === 1 ? "" : "s"}, of which factor{" "}
      <span className="font-mono tabular-nums">{bp(since.factor)}</span>, stock-specific{" "}
      <span className="font-mono tabular-nums">{bp(since.idio)}</span> and cost{" "}
      <span className="font-mono tabular-nums">{bp(since.cost)}</span>.
    </p>
  );
}
