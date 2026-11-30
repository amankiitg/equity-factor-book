// The live book monitor. One document, five tabs, and a first screen for the
// person who wants to know how the book is doing rather than whether the loop
// ran.
//
// The status strip stays above the tabs: the run's state, the close and the
// exception count are what a reader came for, and none of them belongs to one
// tab. The tabs below hold the jobs: the overview (the strategy, the four
// numbers, the exceptions and three pictures), positions (the tables and the
// risk panels), attribution (what the book earned and why), since the rebalance
// (the anchored panels a monthly cadence needs) and operations (the
// reconciliation, the bridge, the run's own detail, staleness and exclusions).
// The diagnostic tabs are the second and third read; the overview is the first.
//
// Every panel is mounted and the inactive ones carry `hidden`. That keeps the
// page's in-document search working across tabs and keeps a tab switch cheap,
// while the accessibility tree still exposes only the selected one.

import { useEffect, useState } from "react";

import { Alerts, ReconciliationPanel } from "./Alerts";
import { AttributionSection } from "./AttributionSection";
import { Bridge } from "./Bridge";
import { Reasons, TopNames } from "./BookSections";
import { bookFacts } from "./book";
import { Details } from "./Details";
import { DrawerSection } from "./DrawerSection";
import { ExposuresSection } from "./ExposuresSection";
import { Movers, RiskConcentration } from "./FutureSections";
import { HedgePanel } from "./HedgePanel";
import { ConstructionTelemetry, MetricsRow } from "./MetricsRow";
import { MonthlyPanels } from "./Monthly";
import { Overview } from "./Overview";
import { loadSnapshot, viewEvents, type ViewEvent } from "./asof";
import { SinceLine } from "./SinceLine";
import { Glossary, Panel } from "./Panel";
import { SectorSection } from "./SectorSection";
import { StatusStrip } from "./StatusStrip";
import { classify } from "./exceptions";
import { dateOnly } from "./format";
import { overallTone, reconciliation, runState } from "./status";
import type { Snapshot } from "./types";

// Re-exported for the page's own tests, which ask what the page says about a
// snapshot without rendering it.
export { health, pillFor, runState, runTone } from "./status";

type View = "overview" | "book" | "attribution" | "rebalance" | "operations";

const TABS: Array<{ key: View; label: string }> = [
  { key: "overview", label: "Overview" },
  { key: "book", label: "Positions" },
  { key: "attribution", label: "Attribution" },
  { key: "rebalance", label: "Since the rebalance" },
  { key: "operations", label: "Operations" },
];

/**
 * The one line a reader needs before trusting anything on Positions: which close the
 * prices are from, and whether the inputs behind the book are current.
 *
 * It used to be a disclosure on Operations, three tabs from the numbers it dates. A
 * stale price is the one fact that changes how every figure below it should be read,
 * so it belongs above them.
 */
function FreshnessLine({ snapshot }: { snapshot: Snapshot }) {
  const priced = dateOnly(snapshot.book_as_of) ?? dateOnly(snapshot.target_close);
  const target = dateOnly(snapshot.target_close);
  const behind = snapshot.run_status?.worst_sessions_behind ?? null;
  const worst = snapshot.run_status?.worst_input ?? null;
  const stale = Boolean(priced && target && priced !== target);
  return (
    <p data-freshness="positions" className="text-xs text-slate-600">
      prices are from the{" "}
      <span className="font-mono">{priced ?? "unknown"}</span> close
      {stale ? ` (not tonight's ${target})` : ""}.{" "}
      {behind === null || behind <= 0
        ? "every input is up to date."
        : `the oldest input${worst ? ` (${worst})` : ""} is ${behind} session(s) behind.`}
    </p>
  );
}

export function SnapshotView({
  snapshot,
  now,
  asOf = null,
  events = [],
  onSelect,
  onLatest,
}: {
  snapshot: Snapshot;
  now: Date;
  /** The evening being viewed, or null on the latest document. */
  asOf?: string | null;
  events?: ViewEvent[];
  onSelect?: (date: string) => void;
  onLatest?: () => void;
}) {
  const state = runState(snapshot, now);
  const facts = bookFacts(snapshot);
  const exceptions = classify(snapshot);
  const reconciled = reconciliation(snapshot, exceptions);
  const [view, setView] = useState<View>("overview");

  return (
    <main className="efb-page flex flex-col gap-4 pb-10">
      <header className="efb-topbar">
        <div className="efb-brand">
          <span className="efb-mark" aria-hidden="true">
            EFB
          </span>
          <div>
            <h1>EFB paper book</h1>
            <small>market-neutral equity &middot; monthly rebuild &middot; paper account</small>
          </div>
        </div>
        {events.length > 0 && onSelect ? (
          <label className="efb-asof" data-asof-picker="true">
            <span>view as of</span>
            <select
              value={asOf ?? "latest"}
              onChange={(event) => {
                const value = event.target.value;
                if (value === "latest") onLatest?.();
                else onSelect(value);
              }}
            >
              <option value="latest">latest</option>
              {events.map((row) => (
                <option key={row.date} value={row.date}>
                  {row.label}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <div className="efb-tabs" role="tablist" aria-label="view">
          {TABS.map((tab, index) => (
            <button
              key={tab.key}
              type="button"
              role="tab"
              data-view={tab.key}
              // The tab's own number, drawn by the stylesheet beside the label: a
              // reader who is told "the fourth tab" can find it, and the button's
              // accessible name stays the word it says.
              data-index={String(index + 1).padStart(2, "0")}
              aria-selected={view === tab.key}
              aria-controls={`panel-${tab.key}`}
              onClick={() => setView(tab.key)}
              className="efb-tab"
            >
              {tab.label}
            </button>
          ))}
        </div>
      </header>
      {asOf ? (
        <div className="efb-asof-banner" data-asof-banner={asOf}>
          <span>
            viewing <strong>{asOf}</strong>, not latest
          </span>
          <button type="button" onClick={() => onLatest?.()} data-asof-latest="true">
            back to latest
          </button>
        </div>
      ) : null}
      <StatusStrip
        snapshot={snapshot}
        now={now}
        state={state}
        tone={overallTone(state.tone, reconciled.tone)}
        reconciled={reconciled}
        exceptions={exceptions}
      />

      <div role="tabpanel" id="panel-overview" hidden={view !== "overview"}>
        <Overview
          snapshot={snapshot}
          state={state}
          reconciled={reconciled}
          exceptions={exceptions}
          now={now}
          asOf={asOf}
        />
      </div>

      {/* The attribution panel sits before positions in the document so the
          positions drawer stays the last reading section, which is the order a
          reader moves in when the tab is open. The tab buttons keep their own
          order above. */}
      <div role="tabpanel" id="panel-attribution" hidden={view !== "attribution"}>
        {snapshot.attribution ? null : (
          <p
            data-attribution="absent"
            className="rounded border border-slate-200 bg-white p-3 text-sm text-slate-600"
          >
            this snapshot carries no attribution block, so there is nothing to attribute
            here: it was published before the attribution step ran, or the step wrote no
            day for its close. The book monitor is unaffected.
          </p>
        )}
        {asOf ? <SinceLine snapshot={snapshot} asOf={asOf} /> : null}
        <AttributionSection attribution={snapshot.attribution} snapshot={snapshot} asOf={asOf} />
        <div data-columns="attribution" className="grid gap-3 lg:grid-cols-2">
          <div className="flex flex-col gap-3">
            <RiskConcentration snapshot={snapshot} />
          </div>
          <div className="flex flex-col gap-3">
            <Movers snapshot={snapshot} />
          </div>
        </div>
      </div>

      <div role="tabpanel" id="panel-rebalance" hidden={view !== "rebalance"}>
        {snapshot.monthly ? (
          <MonthlyPanels monthly={snapshot.monthly} />
        ) : (
          <p
            data-rebalance-absent="true"
            className="rounded border border-slate-200 bg-white p-3 text-sm text-slate-600"
          >
            this snapshot carries no anchored block, so there is no rebalance close to
            measure from. Positions and Attribution still render.
          </p>
        )}
        {/* The bridge is the rebalance's own arithmetic, so it lives on the tab about
            the rebalance rather than among the run's diagnostics. */}
        <div className="mt-3">
          <Details hook="bridge" summary="bridge: tonight's orders, from the book they were built from to the account">
            <Bridge snapshot={snapshot} />
          </Details>
        </div>
      </div>

      <div role="tabpanel" id="panel-operations" hidden={view !== "operations"}>
        <div className="flex flex-col gap-2">
          {/* The reconciliation is open on load: it is the tab's first question, and a
              reader who has to open a disclosure to find the answer reads the tab as
              having none. The run's own verdict, the exits and the missed fills stay
              one tap away. */}
          <ReconciliationPanel
            snapshot={snapshot}
            reconciled={reconciled}
            exceptions={exceptions}
          />
          <Details
            hook="run-detail"
            summary="run detail: the run's verdict and how the book was built"
          >
            <Alerts
              snapshot={snapshot}
              state={state}
              reconciled={reconciled}
              exceptions={exceptions}
              reconcile={false}
            />
          </Details>
          <ConstructionTelemetry snapshot={snapshot} />
          {/* The glossary is its own disclosure. It used to be wrapped in a second
              one with the same title, which is a header over a header and a click
              that opens nothing. */}
          <Glossary />
        </div>
      </div>

      <div role="tabpanel" id="panel-book" hidden={view !== "book"}>
        <div className="flex flex-col gap-3">
          <FreshnessLine snapshot={snapshot} />
          <MetricsRow snapshot={snapshot} facts={facts} />
          <div data-columns="true" className="grid gap-3 lg:grid-cols-2">
            <div className="flex flex-col gap-3">
              <HedgePanel snapshot={snapshot} facts={facts} monthly={snapshot.monthly} />
              <ExposuresSection snapshot={snapshot} />
              {snapshot.monthly ? null : <Reasons facts={facts} snapshot={snapshot} />}
            </div>
            <div className="flex flex-col gap-3">
              <SectorSection
                snapshot={snapshot}
                sectors={facts.sectors}
                monthly={snapshot.monthly}
              />
              <TopNames facts={facts} monthly={snapshot.monthly} />
            </div>
          </div>
          <DrawerSection snapshot={snapshot} facts={facts} />
        </div>
      </div>
    </main>
  );
}

type Load =
  | { kind: "loading" }
  | { kind: "loaded"; snapshot: Snapshot }
  | { kind: "missing" }
  | { kind: "error"; detail: string };

export function App({ now = () => new Date() }: { now?: () => Date }) {
  const [load, setLoad] = useState<Load>({ kind: "loading" });
  // The latest document is kept apart from the one on screen: "latest" is always the
  // first read, and choosing an evening swaps in its archive without losing it.
  const [latest, setLatest] = useState<Snapshot | null>(null);
  const [asOf, setAsOf] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    fetch("/api/snapshot")
      .then(async (response) => {
        if (response.status === 404) {
          if (live) setLoad({ kind: "missing" });
          return;
        }
        if (!response.ok) {
          if (live) setLoad({ kind: "error", detail: `the endpoint answered ${response.status}` });
          return;
        }
        const snapshot = (await response.json()) as Snapshot;
        if (live) {
          setLatest(snapshot);
          setLoad({ kind: "loaded", snapshot });
        }
      })
      .catch((error: unknown) => {
        if (live) setLoad({ kind: "error", detail: String(error) });
      });
    return () => {
      live = false;
    };
  }, []);

  if (load.kind === "loading") {
    return <p className="p-6">loading the snapshot...</p>;
  }
  if (load.kind === "missing") {
    return (
      <div className="p-6">
        <Panel
          tone="bad"
          title="no snapshot at all"
          detail="the page cannot show a book: no run has written a snapshot yet"
        />
      </div>
    );
  }
  if (load.kind === "error") {
    return (
      <div className="p-6">
        <Panel tone="bad" title="the snapshot could not be read" detail={load.detail} />
      </div>
    );
  }
  const events = viewEvents(latest ?? load.snapshot);
  const choose = (date: string): void => {
    setError(null);
    loadSnapshot(date)
      .then((snapshot) => {
        setAsOf(date);
        setLoad({ kind: "loaded", snapshot });
      })
      .catch((caught: unknown) => setError(String(caught)));
  };
  const back = (): void => {
    setError(null);
    setAsOf(null);
    if (latest) setLoad({ kind: "loaded", snapshot: latest });
  };
  return (
    <>
      {error ? (
        <p className="p-3 text-sm text-red-700" data-asof-error="true">
          {error}
        </p>
      ) : null}
      <SnapshotView
        snapshot={load.snapshot}
        now={now()}
        asOf={asOf}
        events={events}
        onSelect={choose}
        onLatest={back}
      />
    </>
  );
}

export default App;
