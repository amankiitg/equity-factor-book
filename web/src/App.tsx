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

import { useEffect, useRef, useState } from "react";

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
import { MonthlyPanels, SinceSection } from "./Monthly";
import { Overview } from "./Overview";
import { defaultStart, loadSnapshot, viewEvents, type ViewEvent } from "./since";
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

/** The tab's own name: "Since 11-04", or the plain one before a start is known. */
const sinceLabel = (start: string | null): string => (start ? "Since " + start.slice(5) : "Since the rebalance");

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

/**
 * Which close the two "since" readings start from, in the top bar.
 *
 * The list is the document's own: every rebalance close it carries and every evening
 * the drift guard fired, newest first, each with the reason it is on the list. The
 * default is the last rebalance, which is the question the page answered before the
 * picker existed.
 */
function StartPicker({
  start,
  events,
  onSelect,
}: {
  start: string | null;
  events: ViewEvent[];
  onSelect: (date: string) => void;
}) {
  if (!events.length) return null;
  return (
    <label className="efb-asof" data-start-picker="true">
      <span>start</span>
      <select
        value={start ?? events[events.length - 1].date}
        onChange={(event) => onSelect(event.target.value)}
      >
        {events.map((row) => (
          <option key={row.date} value={row.date}>
            {row.label}
          </option>
        ))}
      </select>
    </label>
  );
}

/** The line the two tabs that stay on the latest close carry, so the page says so. */
function NowLine({ where }: { where: string }) {
  return (
    <p data-now={where} className="text-xs text-slate-600">
      these figures are the latest close, not the start date: {where} always reads the
      current book.
    </p>
  );
}

export function SnapshotView({
  snapshot,
  now,
  start = null,
  startDoc = null,
  startError = null,
  events = [],
  onSelect,
}: {
  snapshot: Snapshot;
  now: Date;
  /** The close the "since" readings start from, or null on a document with none. */
  start?: string | null;
  /** That evening's archived document, once it is loaded. */
  startDoc?: Snapshot | null;
  startError?: string | null;
  events?: ViewEvent[];
  onSelect?: (date: string) => void;
}) {
  const state = runState(snapshot, now);
  const facts = bookFacts(snapshot);
  const exceptions = classify(snapshot);
  const reconciled = reconciliation(snapshot, exceptions);
  const [view, setView] = useState<View>("overview");
  // What the chosen close was: a rebalance, or the guard firing that repaired the book.
  // The tab's heading names it, so a reader knows which question the numbers answer.
  const startEvent: { date: string; reason: string | null } | null = start
    ? (events.find((row) => row.date === start) ?? { date: start, reason: null })
    : null;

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
        {onSelect ? <StartPicker start={start} events={events} onSelect={onSelect} /> : null}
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
              {tab.key === "rebalance" ? sinceLabel(start) : tab.label}
            </button>
          ))}
        </div>
      </header>
      {startError ? (
        <p className="efb-asof-banner" data-start-error="true">
          {startError}
        </p>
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
          start={start}
          startReason={startEvent?.reason ?? null}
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
        <AttributionSection
          attribution={snapshot.attribution}
          snapshot={snapshot}
          start={start}
          startReason={startEvent?.reason ?? null}
        />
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
          <SinceSection
            snapshot={snapshot}
            start={start}
            reason={startEvent?.reason ?? null}
            startDoc={startDoc}
          />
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
          <NowLine where="Operations" />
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
          <NowLine where="Positions" />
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
  // The latest document is the page. A start date never swaps it out: choosing an
  // earlier close only loads that evening's archive, and only when the tab that
  // compares two books needs it.
  const [latest, setLatest] = useState<Snapshot | null>(null);
  const [start, setStart] = useState<string | null>(null);
  const [archive, setArchive] = useState<{ date: string; snapshot: Snapshot } | null>(null);
  const [startError, setStartError] = useState<string | null>(null);
  // One read at a time: a slow archive that lands after a faster one must not
  // overwrite it, so each request carries its own number.
  const asked = useRef(0);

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
  const fallback = defaultStart(latest ?? load.snapshot);
  const chosen = start ?? fallback;
  const startDoc = archive && archive.date === chosen ? archive.snapshot : null;
  const choose = (date: string): void => {
    setStart(date);
    setStartError(null);
    // The default start needs no archive: its numbers are the document's own.
    if (date === fallback) {
      setArchive(null);
      return;
    }
    if (archive?.date === date) return;
    const id = (asked.current += 1);
    loadSnapshot(date)
      .then((snapshot) => {
        if (asked.current === id) setArchive({ date, snapshot });
      })
      .catch((caught: unknown) => {
        if (asked.current !== id) return;
        setArchive(null);
        setStartError(String(caught));
      });
  };
  return (
    <SnapshotView
      snapshot={load.snapshot}
      now={now()}
      start={chosen}
      startDoc={startDoc}
      startError={startError}
      events={events}
      onSelect={choose}
    />
  );
}

export default App;
