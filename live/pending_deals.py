"""The pending-deal filter, and the one merger row the loop may write itself.

Two jobs, one read of the broker's merger announcements.

**The filter.** The loop should not buy a name whose price is pinned to a deal. A
target does not trade on its own fundamentals between announcement and completion:
it trades at the consideration less a spread that closes as the date approaches, so
a signal fitted on its own history is measuring the deal, and the sizing is buying a
bond substitute. The filter therefore leaves a *target* out of tonight's book, and a
held target is sold on a rebalance day rather than carried through the spread (owner
decision, 2026-12-15). The completion session itself is priced by the merger record
in `live.corporate_actions` rather than by a return the vendor never printed.

**The guard.** Only the target. The acquirer keeps trading on its own fundamentals for
the whole of the deal - it is the one paying, and its own price is a real price - so a
book that held KMB is not filtered by KMB buying Kenvue. A record therefore filters
the target symbol and nothing else, and a symbol that only appears as the acquirer is
never a reason to leave the book. That is the target-only guard this was approved
with on 2026-12-04.

**Pending is the date.** A deal is pending until its effective (ex) date has passed
(owner decision, 2026-12-15). The announcement's subtype is not the test: the feed
carries a bare merger record, an update and a completion, and the date is the one
thing that says when the target stops trading on its own. A record with no date
cannot be said to have passed, so it stays pending - the safe direction.

**The rows are written only where the loop is sure.** The broker's announcement
carries terms - the acquirer's shares per target share (`new_rate`) and the cash leg
(`cash`) - and an update record carries them before the completion. Automatic
writing is narrow by owner decision (2026-12-15): only a **plain cash** deal, only
when the tracked (universe) name is clearly the **target**, and only once its
effective date has arrived. Everything else - a stock or cash-and-stock deal, a
record with no terms, a record whose roles are unclear - is **flagged in the email
instead of written**, so a person records it by hand. If the feed names both sides as
the target in two records for the same pair, the roles are unclear and nothing is
written.

Nothing here talks to the broker or the store. The caller reads the announcements
(`live.alpaca.merger_announcements` owns that read), this module decides what they
mean, and the caller writes the rows it returns.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

import pandas as pd

# The reason a filtered target carries in the one exclusion line. Kept to one phrase
# the owner can read, like "no usable close at the close" and "no GICS row".
PENDING_REASON = "pending acquisition, announced"
# The row's source, so a reader can tell an automatic record from a manual one and
# from the vendor's split rows in the same table.
AUTO_SOURCE = "broker.announcement"
COMPLETION = "merger_completion"


@dataclass(frozen=True)
class Deal:
    """One merger announcement, as the two jobs above need it.

    `target` is the name whose series ends, which is the only symbol the filter and
    the row ever name. `acquirer` is kept for the message, never for the filter.
    `ratio` is None when the record carries no share leg (a cash deal, or the terms
    not published); `cash` is 0.0 when it carries no cash leg.
    """

    target: str
    acquirer: str
    subtype: str
    cash: float = 0.0
    ratio: float | None = None
    effective: pd.Timestamp | None = None

    @property
    def cash_only(self) -> bool:
        """A plain cash deal: a cash leg and no share leg."""
        return self.ratio is None and self.cash > 0

    @property
    def priced_terms(self) -> bool:
        """Whether the record carries a cash leg or a share ratio to price with."""
        return self.cash > 0 or self.ratio is not None

    def label(self) -> str:
        """`KVUE by KMB` for a sentence."""
        return f"{self.target} by {self.acquirer}" if self.acquirer else self.target


def _text(value: Any) -> str:
    return str(value or "").strip().upper()


def _number(value: Any) -> float | None:
    """A feed number as a float, or None when it is absent, null or unusable."""
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not pd.notna(parsed):
        return None
    return parsed


def _stamp(value: Any) -> pd.Timestamp | None:
    """A feed date as a normalised session, or None when it carries none."""
    if value is None or value == "":
        return None
    try:
        parsed = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(parsed):
        return None
    return parsed.normalize()


def _effective(record: Any) -> pd.Timestamp | None:
    """The date the deal takes effect, from whichever date the feed carries.

    Alpaca's announcement carries `ex_date` for a merger (the session the target
    stops trading under its own symbol) and `payable_date` for the consideration;
    the KVUE record carried neither, which is why a record without one is kept here,
    stays pending, and is never written automatically.
    """
    for field in ("ex_date", "payable_date", "effective_date"):
        stamp = _stamp(getattr(record, field, None))
        if stamp is not None:
            return stamp
    return None


def _subtype(record: Any) -> str:
    raw = getattr(record, "ca_sub_type", "") or ""
    return str(getattr(raw, "value", raw)).strip()


def from_record(record: Any) -> Deal | None:
    """One announcement as a Deal, or None when it names no target.

    A record whose target is its own initiating symbol is not a deal this module can
    read - there is no conversion - so it is dropped rather than filtered on.
    """
    target = _text(getattr(record, "target_symbol", None))
    acquirer = _text(getattr(record, "initiating_symbol", None))
    if not target or target == acquirer:
        return None
    ratio = _number(getattr(record, "new_rate", None))
    cash = _number(getattr(record, "cash", None)) or 0.0
    return Deal(
        target=target,
        acquirer=acquirer,
        subtype=_subtype(record),
        cash=float(cash),
        ratio=None if ratio is None or ratio <= 0 else float(ratio),
        effective=_effective(record),
    )


def deals(records: Iterable[Any] | None) -> list[Deal]:
    """Every usable announcement, one per target.

    Two records for one target are one deal: the feed sends the update and later the
    completion, and the second must not double the row. The record that carries terms
    wins, and on a tie the later effective date wins.
    """
    best: dict[str, Deal] = {}
    for record in records or ():
        deal = from_record(record)
        if deal is None:
            continue
        held = best.get(deal.target)
        if held is None:
            best[deal.target] = deal
            continue
        held_rank = (held.priced_terms, held.effective or pd.Timestamp.min)
        new_rank = (deal.priced_terms, deal.effective or pd.Timestamp.min)
        if new_rank >= held_rank:
            best[deal.target] = deal
    return [best[target] for target in sorted(best)]


def is_pending(deal: Deal, as_of: Any) -> bool:
    """Whether the deal's effective date has not passed on `as_of`.

    A record with no date is pending: the date is what ends it, and a date the feed
    did not carry cannot be assumed to have gone by.
    """
    session = _stamp(as_of)
    if session is None or deal.effective is None:
        return True
    return deal.effective > session


def _swapped(rows: Iterable[Deal]) -> set[str]:
    """Targets whose pair appears with the roles the other way round.

    KMB -> KVUE and KVUE -> KMB in one window is the feed naming the same deal from
    both ends, or the roles swapped. Nothing is written automatically for either.
    """
    pairs = {(row.target, row.acquirer) for row in rows if row.acquirer}
    return {
        target for (target, acquirer) in pairs if acquirer and (acquirer, target) in pairs
    }


def filter_targets(
    rows: Iterable[Deal] | None, symbols: Iterable[str] | None, as_of: Any = None
) -> dict[str, str]:
    """The pending targets in `symbols`, each with the reason to publish.

    The target-only guard lives here: a symbol that is the deal's acquirer is not in
    the answer, and the caller must read this map rather than `pending_acquisitions`
    - the latter names both sides because the mail should, and filtering on it would
    take the buyer out of the book for buying. A deal is pending until its effective
    date has passed (`is_pending`, which reads `as_of`).
    """
    wanted = {_text(symbol) for symbol in symbols or () if _text(symbol)}
    out: dict[str, str] = {}
    for row in rows or ():
        if not is_pending(row, as_of):
            continue
        if row.target not in wanted:
            continue
        out[row.target] = (
            f"{PENDING_REASON}: {row.label()}" if row.acquirer else PENDING_REASON
        )
    return out


def drop_targets(
    names: Iterable[str], mapping: Mapping[str, str] | None
) -> tuple[list[str], list[dict[str, object]]]:
    """The names to keep and the pending targets to drop, in one pass.

    The caller filters every aligned array with the kept mask, so the answer is a
    mask-shaped pair rather than two lists: a name dropped from the sizing and left
    in the design would size the wrong row against the wrong name.
    """
    kept: list[str] = []
    dropped: list[dict[str, object]] = []
    for name in names:
        ticker = _text(name)
        reason = (mapping or {}).get(ticker)
        if reason:
            dropped.append({"ticker": ticker, "reason": reason})
            continue
        kept.append(str(name))
    return kept, dropped


def _not_written_reason(
    deal: Deal, as_of: Any, swapped: set[str]
) -> str:
    """Why a deal gets a line in the email instead of a row in the table."""
    if deal.target in swapped:
        return "the announcement names both sides, roles unclear"
    if deal.ratio is not None:
        return "cash-and-stock deal, record it by hand"
    if deal.cash <= 0:
        return "terms not published"
    if not deal.acquirer:
        return "no acquirer on the record"
    if deal.effective is None:
        return "no effective date on the announcement"
    return ""


def automatic_rows(
    rows: Iterable[Deal] | None,
    as_of: Any,
    symbols: Iterable[str] | None = None,
) -> list[dict[str, object]]:
    """The one row shape the loop may write itself, for this session.

    Owner decision 2026-12-15: **plain cash only**, and only where the tracked name
    is clearly the **target**. So a row is written when the record has a cash leg
    and no share leg, names an acquirer and a target that are not swapped elsewhere
    in the window, the target is one of the tracked symbols, and the effective date
    has arrived. Anything else is `flagged` for the email, not written.

    The shape is `merger_rows`' shape in `live.corporate_actions`, field for field,
    so `mergers_from_rows` reads it back as the same record.
    """
    session = _stamp(as_of)
    if session is None:
        return []
    wanted = {_text(symbol) for symbol in symbols or () if _text(symbol)}
    rows_list = list(rows or ())
    swapped = _swapped(rows_list)
    out: list[dict[str, object]] = []
    for row in rows_list:
        if not wanted or row.target not in wanted:
            continue
        if not row.cash_only or not row.acquirer:
            continue
        if row.target in swapped:
            continue
        if row.effective is None or row.effective > session:
            continue
        out.append(
            {
                "trade_date": row.effective.date().isoformat(),
                "ticker": row.target,
                "effective_date": row.effective.date().isoformat(),
                "factor": None,
                "source": AUTO_SOURCE,
                "cross_check_ratio": None,
                "explained_by": "merger",
                "new_ticker": None,
                "source_rate": 1.0,
                "new_rate": None,
                "cash_per_share": float(row.cash),
            }
        )
    return out


def flagged(
    rows: Iterable[Deal] | None,
    as_of: Any,
    symbols: Iterable[str] | None = None,
) -> list[dict[str, object]]:
    """The deals that touch the book and are not written automatically, with why.

    One line per deal for the email: a name the owner has to record by hand is
    said out loud rather than dropped. A deal that is simply still pending (its date
    has not arrived) is not a flag - the row will be written on the effective date.
    """
    wanted = {_text(symbol) for symbol in symbols or () if _text(symbol)}
    rows_list = list(rows or ())
    swapped = _swapped(rows_list)
    written = {str(row["ticker"]) for row in automatic_rows(rows_list, as_of, wanted)}
    out: list[dict[str, object]] = []
    for row in rows_list:
        if row.target in written:
            continue
        if wanted and row.target not in wanted and row.acquirer not in wanted:
            continue
        # A plain cash deal still waiting for its effective date is not a flag: the
        # row is written on the date, and the pending line already names the name.
        if (
            row.cash_only
            and row.acquirer
            and row.target not in swapped
            and row.effective is not None
            and is_pending(row, as_of)
        ):
            continue
        reason = _not_written_reason(row, as_of, swapped)
        if not reason:
            continue
        out.append(
            {
                "ticker": row.target,
                "acquirer": row.acquirer,
                "reason": reason,
                "terms": f"{row.ratio or 0:g} shares + ${row.cash:g} cash"
                if row.ratio is not None
                else (f"${row.cash:g} cash" if row.cash > 0 else ""),
            }
        )
    return out
