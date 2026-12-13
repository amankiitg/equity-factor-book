"""The pending-deal filter, and the merger row a completion will need.

Two jobs, one read of the broker's merger announcements.

**The filter.** The loop should not buy a name whose price is pinned to a deal. A
target does not trade on its own fundamentals between announcement and completion:
it trades at the consideration less a spread that closes as the date approaches, so
a signal fitted on its own history is measuring the deal, and the sizing is buying a
bond substitute. The filter therefore leaves a *target* out of tonight's book until
the deal completes, and the completion session itself is priced by the merger record
in `live.corporate_actions` rather than by a return the vendor never printed.

**The guard.** Only the target. The acquirer keeps trading on its own fundamentals for
the whole of the deal - it is the one paying, and its own price is a real price - so a
book that held KMB is not filtered by KMB buying Kenvue. A record therefore filters
the target symbol and nothing else, and a symbol that only appears as the acquirer is
never a reason to leave the book. That is the target-only guard this was approved
with on 2026-12-04.

**The rows.** The broker's announcement carries the terms the record needs - the
acquirer's shares per target share (`new_rate`) and the cash leg (`cash`), the same
two numbers the manual `scripts/record_merger.py` writes - and, unlike the KVUE
completion record, an update record carries them before the completion. A row is
written once its effective date has arrived, so the evening that appends the
completion session finds the record `extend_returns` needs without anyone typing in
the numbers. A deal that breaks never gets a row, because a row only appears once the
feed says the date has passed; and if one is wrong, `mergers_from_rows` reads it
back and `_apply_merger` refuses to price a record whose ratio cannot be used.

Nothing here talks to the broker or the store. The caller reads the announcements
(`live.alpaca.pending_acquisitions` owns that read), this module decides what they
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
# The subtype that means the deal has happened. Anything else the feed returns is a
# deal in progress: an update to the terms, or a bare merger record.
COMPLETION = "merger_completion"


@dataclass(frozen=True)
class Deal:
    """One merger announcement, as the two jobs above need it.

    `target` is the name whose series ends, which is the only symbol the filter and
    the row ever name. `acquirer` is kept for the message, never for the filter.
    `ratio` and `cash` are the feed's own numbers: `None` and `0.0` respectively when
    the record does not carry the term, which is the KVUE completion record's shape
    and the reason the manual script exists.
    """

    target: str
    acquirer: str
    subtype: str
    cash: float = 0.0
    ratio: float | None = None
    effective: pd.Timestamp | None = None

    @property
    def pending(self) -> bool:
        """Whether the deal has not completed yet."""
        return self.subtype != COMPLETION

    @property
    def priced_terms(self) -> bool:
        """Whether the record carries a cash leg or a share ratio to price with."""
        return self.cash > 0 or self.ratio is not None

    @property
    def has_deadline(self) -> bool:
        return self.effective is not None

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
    stops trading under its own symbol) and `payable_date` for the consideration; the
    KVUE record carried neither, which is why a record without one is kept here and
    simply never becomes a row on its own. Read defensively because the field set
    differs by `ca_type` and the stub in the tests carries only what the term test
    needs.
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
    wins, and on a tie the later effective date wins, because the later record is the
    one that supersedes.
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


def filter_targets(
    rows: Iterable[Deal] | None, symbols: Iterable[str] | None
) -> dict[str, str]:
    """The pending targets in `symbols`, each with the reason to publish.

    The target-only guard lives here: a symbol that is the deal's acquirer is not in
    the answer, and the caller must read this map rather than `pending_acquisitions`
    - the latter names both sides because the mail should, and filtering on it would
    take the buyer out of the book for buying.
    """
    wanted = {_text(symbol) for symbol in symbols or () if _text(symbol)}
    out: dict[str, str] = {}
    for row in rows or ():
        if not row.pending:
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


def merger_rows(rows: Iterable[Deal] | None, as_of: Any) -> list[dict[str, object]]:
    """The corporate-action rows the announcements imply, for this session.

    A row is written when the record carries terms and its effective date has
    arrived: that is the session whose return `_apply_merger` will price, and until
    then the target is still trading under its own symbol and a row would null the
    returns the panel still needs. The shape is `merger_rows`' shape in
    `live.corporate_actions`, field for field, so `mergers_from_rows` reads it back
    as the same record.
    """
    session = _stamp(as_of)
    if session is None:
        return []
    out: list[dict[str, object]] = []
    for row in rows or ():
        if not row.priced_terms or row.effective is None:
            continue
        if row.effective > session:
            continue
        ratio = row.ratio
        out.append(
            {
                "trade_date": row.effective.date().isoformat(),
                "ticker": row.target,
                "effective_date": row.effective.date().isoformat(),
                "factor": float(ratio) if ratio is not None else None,
                "source": AUTO_SOURCE,
                "cross_check_ratio": None,
                "explained_by": "merger",
                "new_ticker": row.acquirer or None,
                "source_rate": 1.0,
                "new_rate": float(ratio) if ratio is not None else None,
                "cash_per_share": float(row.cash),
            }
        )
    return out
