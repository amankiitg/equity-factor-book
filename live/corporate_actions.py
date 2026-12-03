"""Sprint E11 pre-deploy, item 4b: the corporate-actions rule in the append path.

Two facts collide. The vendor's adjusted close back-adjusts history on a split,
while this pipeline only appends: no stored row may be restated. And E1's outlier
flag is 50%, so a split return of -48% would slip under it. Every future split
would therefore either produce a fake return on the new day or demand a restated
history, and the project forbids the second.

The rule, in the append path only:

1. **Detect.** The vendor's split record for the ticker is primary, and the
   cross-check is a refetch of the last stored session's adjusted close: a ratio
   that differs from 1 is a back-adjustment and it has to match the split factor.
   A mismatch between the two, or a back-adjustment with no split record, stops
   the run as an error naming the ticker. Nothing is guessed.
2. **Compute the new day's return with the factor**, never from the
   back-adjusted history: `r_t = close_t * factor / close_{t-1} - 1`, where the
   factor is new shares per old share. No stored row changes.
3. **Record the event** in `efb.e11_corporate_actions`: ticker, effective date,
   factor, source and the cross-check ratio. The run's `run_status` carries it and
   the notification names it, "split: APH 2:1 applied".
4. **Shares across a split.** The share-count fetch can lag. While the newest
   stored count predates the split's effective date it is on the old basis, so the
   factor applies. The lag is detected by date, never by guessing a plausible
   count.
5. **Held positions across a split, for the live phase.** The broker adjusts the
   share count and the price, so the position's notional is unchanged and the next
   day's trade for an unchanged target is zero. A loop that rebuilt the held
   position from a stored share count would think it held half and buy the other
   half, so the notional is what reconciles and the share count is scaled.
6. **Unexplained large moves are flagged, not blocked.** An appended return above
   40% in absolute value with no corporate action behind it goes into `run_status`
   and the notification. A real crash is a real return.
7. **Spin-offs are corrected from the vendor's own record, on the same terms.**
   A spin-off is the other action that moves one session's return and that neither
   price vendor adjusts: CTVA closed 77.65 on 2026-09-30 and printed 12.57 the next
   day (-83.81%) while the holder was also given one VYLR share worth 68.26. Each
   evening, before the fit reads the returns, the vendor's spin-offs whose ex-date
   is the appended session are read for the universe, and the parent's return is
   replaced by `(parent_close + ratio x child_close) / parent_prior_close - 1` from
   raw closes only. The event is recorded in `efb.e11_corporate_actions` with
   `explained_by` "spinoff", the print it replaced stays in the run's flag with its
   own value, and the row's own cell carries the correction, because that cell is
   the fit's input and the flag is the record. A child close that cannot be read
   nulls that one cell and is named in the message: the run does not stop, and the
   raw print is never left in the fit as if it were a return. A parent the panel
   does not carry, a record for another day and a record outside the universe are
   all dropped rather than guessed at, and a record for a name this book holds whose
   rates cannot be turned into a ratio stops the run the way an unexplained
   back-adjustment does.

   A child that is not a share is not a spin-off child. The vendor files a warrant,
   unit or right distribution as a spin-off, and applying one moves a real return or
   nulls a real close in the name of correcting a print that was never wrong:
   measured on 2026-10-15, `SKYD -> SKYD.WS 1:1` was applied to the 2026-10-14
   session, and SKYD/WS is the SPY holdings file's own zero-weight, sector `-`
   warrant line for the same issuer. Such a record is ignored by both readers - the
   vendor's record before it is applied, and the appendix's stored row before a
   rebuild re-applies it - and it is logged rather than swallowed, because the
   vendor's record is the thing that is wrong.

The 2026-09-03 APH split, measured from the stored rows: the vendor's record says
2:1, the raw close halves from 158.55 on 2026-08-31 to 82.78 on 2026-09-04, and
the panel's APH return on 2026-09-04 is **NaN**, not -48%, because
`returns.compute_returns` uses `pct_change(fill_method=None)` and the four sessions
before it are NaN. The appendix therefore did not carry the split as a fake
return; it carried a hole. This module's rule is what stops the next split from
being a fake return, and it is also what fills that hole going forward without
rewriting a single stored row.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import pandas as pd

from live import store

logger = logging.getLogger(__name__)

TABLE = "e11_corporate_actions"
TABLE_KEY = ("trade_date", "ticker")
LARGE_MOVE = 0.40
# The cross-check reads the vendor's adjusted close, which carries dividends as
# well as splits, so a factor is matched within this band rather than exactly.
# Measured on the real case: APH's stored 158.5500 at 2026-08-31 against a
# refetched 79.1522 is a ratio of 0.499226, one APH quarterly dividend away from
# 0.5. Two real split factors are never within 2% of each other (3:2 against 2:1
# is 25% apart), so the band separates a dividend from a factor, and a deviation
# beyond it that no record explains stops the run.
CROSS_CHECK_TOLERANCE = 0.02
SPLIT_LOOKBACK_DAYS = 10


class CorporateActionsUnavailable(RuntimeError):
    """The recorded corporate actions could not be read.

    A run that cannot read the record cannot tell a corrected session from a raw
    print: a split, spin-off or merger recorded there moves a return that neither
    price vendor adjusts. The evening does not stop over it - the vendor cross-check
    is the other guard - but the failure is named rather than read as an empty
    table, and the position comparison says the read failed instead of calling a
    converted holding a mismatch.
    """


class CrossCheckUnavailable(RuntimeError):
    """The vendor cross-check could not run.

    The one remaining fail-closed case. When the record could be read, the
    cross-check is the extra guard on a large move; when the record could not be
    read, it is the *only* thing that can tell a corrected session from a raw
    print, and every name past the move threshold is out of tonight's book unless
    it clears. A cross-check that cannot run is therefore a run that cannot price
    the session, and it stops rather than trading on prints nothing checked.
    """


@dataclass(frozen=True)
class Split:
    """One vendor split record: effective date and new shares per old share."""

    ticker: str
    effective_date: pd.Timestamp
    factor: float
    source: str = "yfinance.splits"

    @property
    def ratio_label(self) -> str:
        """`2:1` style, for a message."""
        return f"{self.factor:g}:1"


def register_table() -> None:
    """Put the corporate-actions table into the store's registry."""
    if TABLE not in store.TABLES:
        store.TABLES = store.TABLES + (TABLE,)
    store.TABLE_KEYS[TABLE] = TABLE_KEY


register_table()


def _normalized(stamp: Any) -> pd.Timestamp:
    when = pd.Timestamp(stamp)
    return when.tz_localize(None).normalize() if when.tzinfo else when.normalize()


def vendor_splits(
    ticker: str, fetcher: Callable[[str], Any] | None = None
) -> list[Split]:
    """The vendor's split records for one ticker, oldest first.

    `fetcher` exists so a test drives the rule without the network; the default
    reads yfinance's `splits`, the same vendor the price and share fetches use.
    """
    if fetcher is None:

        def fetcher(name: str) -> Any:
            import yfinance as yf  # noqa: PLC0415 - the vendor, imported late

            return yf.Ticker(name).splits

    raw = fetcher(ticker)
    if raw is None or len(raw) == 0:
        return []
    out: list[Split] = []
    for stamp, factor in raw.items():
        when = pd.Timestamp(stamp)
        value = float(factor)
        if pd.isna(when) or not math.isfinite(value) or value <= 0:
            continue
        out.append(Split(ticker=ticker, effective_date=_normalized(when), factor=value))
    return sorted(out, key=lambda split: split.effective_date)


def recent_splits(
    tickers: list[str],
    session: pd.Timestamp,
    fetcher: Callable[[str], Any] | None = None,
    lookback_days: int = SPLIT_LOOKBACK_DAYS,
) -> list[Split]:
    """Every ticker's split records within the lookback of the appended session.

    Only the window that can matter is asked about: a split older than the stored
    history's last session cannot change the new day's return.
    """
    floor = _normalized(session) - pd.Timedelta(days=lookback_days)
    out: list[Split] = []
    for ticker in tickers:
        out.extend(
            split
            for split in vendor_splits(ticker, fetcher=fetcher)
            if split.effective_date >= floor
        )
    return sorted(out, key=lambda split: (split.effective_date, split.ticker))


def cross_check_ratio(stored_adjusted_close: float, refetched: float) -> float:
    """Refetched over stored, for the last stored session's adjusted close.

    A value that differs from 1 is a back-adjustment: the vendor has restated a
    session this pipeline already holds, which only a split does.
    """
    if not math.isfinite(stored_adjusted_close) or stored_adjusted_close <= 0:
        raise ValueError(
            "the stored adjusted close is not a usable price to cross-check against"
        )
    if not math.isfinite(refetched) or refetched <= 0:
        raise ValueError("the refetched adjusted close is not a usable price")
    return float(refetched) / float(stored_adjusted_close)


def _agrees(ratio: float, factor: float) -> bool:
    """Whether a back-adjustment ratio matches a split factor or its inverse.

    The vendor restates the older session, so the refetched value is the stored
    one divided by the factor; a factor below 1 (a reverse split) flips that.
    """
    return (
        abs(ratio * factor - 1.0) <= CROSS_CHECK_TOLERANCE
        or abs(ratio / factor - 1.0) <= CROSS_CHECK_TOLERANCE
    )


def resolve_split(
    ticker: str,
    ratio: float,
    splits: list[Split],
    session: pd.Timestamp | None = None,
    lookback_days: int = SPLIT_LOOKBACK_DAYS,
) -> Split | None:
    """The split the back-adjustment is, or an error naming the ticker.

    A ratio of 1 needs no split and any record is then irrelevant. A ratio that
    differs from 1 must be explained by a record near the session being appended;
    anything else stops the run rather than being guessed at.
    """
    if abs(ratio - 1.0) <= CROSS_CHECK_TOLERANCE:
        return None
    if not splits:
        # No record to resolve. Whether that is fatal is the caller's question: the
        # append path drops the name for the session (see `Suspended`), and a caller
        # asking only for the split gets None.
        return None
    if session is not None:
        floor = _normalized(session) - pd.Timedelta(days=lookback_days)
        near = [split for split in splits if split.effective_date >= floor]
        if near:
            splits = near
    matching = [split for split in splits if _agrees(ratio, split.factor)]
    if not matching:
        factors = ", ".join(f"{split.factor:g}" for split in splits)
        raise ValueError(
            f"{ticker}: the vendor back-adjusted the last stored session "
            f"(ratio {ratio:.6f}) but its split records say {factors}, so the run "
            f"stops rather than guessing which is right"
        )
    return matching[-1]


def adjusted_return(close_t: float, factor: float, close_previous: float) -> float:
    """The split-adjusted simple return of the first post-split session.

    `close_t * factor / close_{t-1} - 1`, with the factor in new shares per old
    share. Both closes are raw prices on their own basis, which is the point: the
    back-adjusted history is never the numerator.
    """
    if not math.isfinite(close_previous) or close_previous <= 0:
        raise ValueError("the previous close is not a usable price")
    if not math.isfinite(close_t) or close_t <= 0:
        raise ValueError("the session's close is not a usable price")
    if not math.isfinite(factor) or factor <= 0:
        raise ValueError("the split factor must be a positive number")
    return float(close_t) * float(factor) / float(close_previous) - 1.0


# --- spin-offs ---------------------------------------------------------------
#
# A spin-off is the other corporate action that moves a return on one session, and
# it is not a split: the parent keeps trading and the shareholder is given shares
# of the company that was spun out. CTVA's Vylor spin-off on 2026-10-01 is the case
# this exists for: CTVA closed 77.65 on 2026-09-30 and printed 12.57 the next day,
# a raw -83.81% that is not a loss, because the holder also received one VYLR
# share worth 68.26. Neither the price vendor's adjusted close nor Alpaca's
# `adjustment=all` corrects it (measured: both carry the raw print), so the
# correction has to be applied here, from the parent's and the child's raw closes
# and the vendor's own spin-off record.
#
# The rule mirrors the split rule in every respect that matters: it applies to the
# appended session before the fit reads the returns, it computes from raw closes
# on their own bases, it restates no stored row, and it records the event.

SPINOFF_SOURCE = "alpaca.corporate_actions"
# A cash-and-stock merger is the third shape. Its terms come from the target's
# filing, not the broker's announcement (which carried `cash=0.0` for KVUE -> KMB),
# so the record is manual rather than the vendor's.
MERGER_SOURCE = "manual.record"

# The line markers that mean a symbol is not the issuer's share: a warrant, a unit
# and a right are the three the vendor and the holdings files both spell with a
# separator and a short suffix, and none of them is a spin-off child. Measured on
# 2026-10-15: Alpaca reported `source_symbol SKYD, new_symbol SKYD.WS, 1:1` on the
# 2026-10-14 ex-date, the run applied it, and SKYD/WS is the SPY holdings file's own
# zero-weight, sector `-` warrant line for the same issuer - the distribution of a
# warrant is not the grant of a share, so the parent's print does not understate what
# the session paid and there is nothing to correct. The separators are the three the
# two sources use (`/` in SSGA's file, `.` and `-` at the vendor) and the marker is
# the last component, so `BRK.B` (a share class, no marker) and `VYLR` (a real child)
# are untouched.
DERIVATIVE_MARKERS = frozenset(
    {"WS", "WT", "W", "WTS", "U", "UN", "UNIT", "R", "RT", "RIGHT"}
)


def is_derivative_line(ticker: Any) -> bool:
    """Whether a symbol is a warrant, unit or right line rather than a share.

    Only ever asked about a child: a child is what the rule buys a close for and
    what makes the parent's print look like a loss. A symbol with no separator
    (`VYLR`, `CTVA`) is never a derivative line, which is what keeps the real
    spin-offs working.
    """
    symbol = str(ticker or "").strip().upper()
    spaced = symbol.replace("-", "/").replace(".", "/")
    parts = [part for part in spaced.split("/") if part]
    if len(parts) < 2:
        return False
    return parts[-1] in DERIVATIVE_MARKERS


@dataclass(frozen=True)
class Spinoff:
    """One vendor spin-off record: the parent, the child and the share ratio.

    `child_per_parent` is None when the record cannot be used at all, and
    `unusable_reason` then says in one phrase what is missing. A record like that is
    kept rather than dropped: the parent's cell still has to be nulled and the owner
    still has to be told the name, which is the same shape as a child whose close
    cannot be read.
    """

    parent: str
    child: str
    ex_date: pd.Timestamp
    child_per_parent: float | None
    source_rate: float = 1.0
    new_rate: float = 1.0
    source: str = SPINOFF_SOURCE
    unusable_reason: str | None = None

    @property
    def applicable(self) -> bool:
        """Whether the record carries a ratio the rule can apply."""
        return self.unusable_reason is None

    @property
    def ratio_label(self) -> str:
        """`1:1` style, for a message."""
        if self.child_per_parent is None:
            return "no ratio"
        return f"{self.child_per_parent:g}:1"

    @property
    def label(self) -> str:
        """`spinoff: CTVA -> VYLR 1:1 applied`, in the split line's own shape."""
        if not self.applicable:
            return (
                f"spinoff: {self.parent} -> {self.child or '?'} not applied: "
                f"{self.unusable_reason}"
            )
        return f"spinoff: {self.parent} -> {self.child} {self.ratio_label} applied"


@dataclass(frozen=True)
class SpinoffOutcome:
    """What the rule did to one parent's row, for the record and the flag.

    `raw_return` is the print the artifact carried before the rule touched it: it is
    what the 40% flag reads and what a person has to be able to find afterwards.
    `adjusted_return` is what the row now holds, or None when the cell was nulled
    instead, which happens for two reasons that have to stay apart: the child's close
    could not be read (`missing_child`), or the vendor's own record could not be used
    at all (`unusable_record`).
    """

    spinoff: Spinoff
    session: pd.Timestamp
    raw_return: float | None
    adjusted_return: float | None
    child_close: float | None
    # The two shares of the parent's value when the record's ratio and the vendor's
    # own split factor do not describe the same distribution: what the ratio and the
    # child's price imply, and what the factor implies. None when they agree, or when
    # the row carries no factor to check against.
    disagreement: tuple[float, float] | None = None

    @property
    def unusable_record(self) -> bool:
        """Whether the vendor's record itself carried no usable ratio."""
        return not self.spinoff.applicable

    @property
    def missing_child(self) -> bool:
        return self.child_close is None and not self.unusable_record

    @property
    def contradicted_by_the_factor(self) -> bool:
        """Whether the record's ratio and the vendor's factor price the same event.

        The 2026-06-29 HON record is the case: `new_rate` 0.5 with the child at
        $220.19 and the parent's prior close at $232.21 says 47% of the parent was
        distributed, while the vendor's own `split_factor` on the same row, 0.9535,
        says 4.7% and the parent's as-traded price fell 6.5%. One of the two fields
        is wrong by an order of magnitude, and applying the rate wrote +45.5% into a
        return the session actually paid as -6.5%.
        """
        return self.disagreement is not None

    @property
    def raises_flag(self) -> bool:
        """Whether the print this replaced is worth a flag of its own.

        The raw print above the large-move threshold is the event a reader looks
        for, and a nulled cell is always worth saying: the one thing that must not
        happen is a row that changed for a reason nothing records.
        """
        if self.missing_child or self.unusable_record:
            return True
        if self.contradicted_by_the_factor:
            return True
        raw = self.raw_return
        return raw is not None and abs(raw) > LARGE_MOVE


@dataclass(frozen=True)
class Merger:
    """One cash-and-stock merger record: the target, the acquirer and the terms.

    `acquirer_per_target` is the acquirer shares received per target share and
    `cash_per_share` the cash leg, so a holder ends the completion session with
    `acquirer_per_target x acquirer shares` plus cash for every target share. A
    record whose ratio cannot be used is kept rather than dropped, with
    `unusable_reason` saying in one phrase what is missing: the target's cell still
    has to be nulled and the owner still has to be told the name.
    """

    target: str
    acquirer: str
    completion_date: pd.Timestamp
    acquirer_per_target: float | None
    cash_per_share: float = 0.0
    source: str = MERGER_SOURCE
    unusable_reason: str | None = None

    @property
    def applicable(self) -> bool:
        """Whether the record carries a ratio the rule can apply."""
        return self.unusable_reason is None

    @property
    def cash_only(self) -> bool:
        """A target bought entirely for cash: no acquirer line to price against.

        The 2026-12-02 AES and TECH closings are this shape. There is no acquirer
        symbol and no share ratio, so the completion session return is the cash
        consideration over the target own prior close and nothing else.
        """
        return (
            self.unusable_reason is None
            and self.acquirer_per_target == 0.0
            and self.cash_per_share > 0
        )

    @property
    def ratio_label(self) -> str:
        """`0.14625 acquirer shares + $3.5 cash` style, for a message."""
        if self.cash_only:
            return f"${self.cash_per_share:g} cash per share"
        if self.acquirer_per_target is None:
            return "no ratio"
        return (
            f"{self.acquirer_per_target:g} acquirer shares + "
            f"${self.cash_per_share:g} cash"
        )

    @property
    def label(self) -> str:
        """`merger: KVUE -> KMB 0.14625 shares + $3.5 cash applied`."""
        if not self.applicable:
            return (
                f"merger: {self.target} -> {self.acquirer or '?'} not applied: "
                f"{self.unusable_reason}"
            )
        if self.cash_only:
            return f"merger: {self.target} bought for cash, {self.ratio_label} applied"
        return f"merger: {self.target} -> {self.acquirer} {self.ratio_label} applied"


@dataclass(frozen=True)
class MergerOutcome:
    """What the rule did to one target's rows, for the record and the flag.

    `raw_return` is the print the artifact carried before the rule touched it (a NaN
    for a name whose close disappeared on the completion session). `adjusted_return`
    is the completion session's total return, or None when the cell was nulled. The
    target has no series to continue, so the rule also nulls its later rows and
    `nulled_after` counts them.
    """

    merger: Merger
    session: pd.Timestamp
    raw_return: float | None
    adjusted_return: float | None
    acquirer_close: float | None
    nulled_after: int = 0

    @property
    def unusable_record(self) -> bool:
        """Whether the record itself carried no usable ratio."""
        return not self.merger.applicable

    @property
    def missing_close(self) -> bool:
        return self.adjusted_return is None and not self.unusable_record

    @property
    def raises_flag(self) -> bool:
        if self.unusable_record or self.missing_close:
            return True
        raw = self.raw_return
        return raw is not None and abs(raw) > LARGE_MOVE


def vendor_spinoffs(
    session: pd.Timestamp,
    universe: list[str],
    fetcher: Callable[[list[str], pd.Timestamp], list[dict[str, Any]]] | None = None,
) -> list[Spinoff]:
    """Every spin-off the vendor reports with `session` as its ex-date.

    Asked for the universe and filtered to the day, because the action is only
    relevant when its ex-date is the session being appended. A record for a name
    the book does not hold is dropped.

    A record for one it does hold that cannot be used, whether because it names no
    child symbol or because its rates cannot form a share ratio, is kept with
    `child_per_parent` None rather than raising. The evening goes on, that one cell
    is nulled so the raw print cannot be read as a return, and the phrase in
    `unusable_reason` is what the message names. Stopping the run would be worse than
    the hole: the orders are sent before this rule runs, and a vendor field coming
    back empty is not the book's problem to solve by refusing to price it.
    """
    names = sorted({str(ticker) for ticker in universe if str(ticker)})
    if not names:
        return []
    records = (fetcher or _default_spinoff_fetch)(names, _normalized(session))
    wanted = set(names)
    out: list[Spinoff] = []
    for record in records or []:
        parent = str(record.get("parent") or "").strip()
        if parent not in wanted:
            continue
        child = str(record.get("child") or "").strip()
        if is_derivative_line(child):
            # A warrant, unit or right the vendor filed as a spin-off child is not a
            # grant of a share: the parent's print does not understate the session, so
            # there is nothing to correct and applying the record would only null a
            # real close or move a real return. Reported rather than swallowed,
            # because the vendor's own record is what is wrong.
            logger.warning(
                "ignored a spin-off record for %s: %s is a warrant, unit or right "
                "line, not a spin-off child",
                parent,
                child,
            )
            continue
        source_rate = float(record.get("source_rate") or 0.0)
        new_rate = float(record.get("new_rate") or 0.0)
        when = record.get("ex_date")
        ex_date = _normalized(session if when is None else when)
        unusable: str | None = None
        if not child:
            unusable = "no child symbol"
        elif (
            not math.isfinite(source_rate)
            or not math.isfinite(new_rate)
            or source_rate <= 0
            or new_rate <= 0
        ):
            unusable = (
                f"source_rate {source_rate!r} and new_rate {new_rate!r} cannot "
                f"form a share ratio"
            )
        out.append(
            Spinoff(
                parent=parent,
                child=child,
                ex_date=ex_date,
                child_per_parent=(
                    None if unusable is not None else new_rate / source_rate
                ),
                source_rate=source_rate,
                new_rate=new_rate,
                unusable_reason=unusable,
            )
        )
    return sorted(out, key=lambda spinoff: (spinoff.parent, spinoff.child))


def _default_spinoff_fetch(
    symbols: list[str], session: pd.Timestamp
) -> list[dict[str, Any]]:
    """The vendor's spin-offs for a list of names and a session, from Alpaca."""
    from live import alpaca  # noqa: PLC0415 - the vendor, imported late

    return alpaca.spin_offs(symbols, session)


def spinoff_return(
    parent_close: float,
    child_close: float,
    child_per_parent: float,
    parent_previous_close: float,
) -> float:
    """The parent's total return across the spin-off's ex-date.

    `(parent_close + ratio x child_close) / parent_previous_close - 1`, with the
    ratio in child shares per parent share: the holder ends the session with the
    parent it had plus the child it was given, so the two together are what the
    session paid, over the parent's own prior close. Every input is a raw close on
    its own basis, and no stored row is involved.
    """
    if not math.isfinite(parent_previous_close) or parent_previous_close <= 0:
        raise ValueError("the parent's previous close is not a usable price")
    if not math.isfinite(parent_close) or parent_close <= 0:
        raise ValueError("the parent's close is not a usable price")
    if not math.isfinite(child_close) or child_close <= 0:
        raise ValueError("the child's close is not a usable price")
    if not math.isfinite(child_per_parent) or child_per_parent <= 0:
        raise ValueError("the child's shares per parent share must be positive")
    return (float(parent_close) + float(child_per_parent) * float(child_close)) / float(
        parent_previous_close
    ) - 1.0


# How far the record's own ratio and the vendor's split factor may disagree before the
# record is treated as unusable, as a share of the parent's prior close. Measured over
# the 21 stored share distributions that carry a factor: the widest legitimate
# disagreement is 4.3 points (J/AMTM 2024, where the child is priced at a different
# close from the one the factor used), and the HON 2026 row is 42.8 points. Ten
# points sits between the two with room on both sides.
DISTRIBUTION_TOLERANCE = 0.10


def distribution_disagreement(
    factor: float | None, child_value: float, previous_close: float
) -> tuple[float, float] | None:
    """The record's implied distribution against the vendor's own split factor.

    Both are measured as a share of the parent's **restated** prior close, which is
    the close the vendor's factor produces (`previous_close x factor`): the factor is
    the restatement the series itself carries, so it is the denominator the two
    readings have in common. `child_value` is the rate times the child's close, in
    dollars per parent share. A factor above one scales the history up and a factor
    below one scales it down, so the distribution the factor describes is
    `1 - 1/factor` or `1 - factor` respectively. Returns None when there is no factor
    to check against or the two agree inside `DISTRIBUTION_TOLERANCE`.
    """
    if factor is None or not math.isfinite(factor) or factor <= 0:
        return None
    if abs(factor - 1.0) <= 1e-9:
        # A factor of exactly one is the vendor saying no adjustment happened on this
        # row at all, which is the shape `wide_to_long` fills for a row it has no
        # action for: there is nothing to compare the record with.
        return None
    if not math.isfinite(previous_close) or previous_close <= 0:
        return None
    restated = float(previous_close) * float(factor)
    implied = float(child_value) / restated
    if not math.isfinite(implied):
        # A record with no usable child price or rate says nothing about the
        # distribution; the missing-child and unusable-record paths report it.
        return None
    by_factor = (1.0 - 1.0 / factor) if factor > 1.0 else (1.0 - factor)
    if abs(implied - by_factor) <= DISTRIBUTION_TOLERANCE:
        return None
    return (float(implied), float(by_factor))


def _close_before(
    prices_frame: pd.DataFrame, ticker: str, session: pd.Timestamp
) -> float | None:
    """The last stored close before `session`, which is the prior close."""
    _, close, _ = _stored_pair(prices_frame, ticker, session)
    return close


def _set_return(
    frame: pd.DataFrame, session: pd.Timestamp, ticker: str, value: float
) -> None:
    """Write one row's return, keeping the log column consistent with it.

    `processed/returns.parquet` carries `r` and `g = ln(1 + r)` in the same row
    (measured: `|g - log1p(r)|` is exactly 0 over the stored panel), so a rule that
    rewrote `r` alone would leave the row internally inconsistent. A null is
    written to both, which is what `log1p` of a null is.
    """
    frame.loc[(session, ticker), "r"] = value
    if "g" in getattr(frame, "columns", []):
        frame.loc[(session, ticker), "g"] = (
            float("nan") if pd.isna(value) else math.log1p(float(value))
        )


def _apply_spinoff(
    frame: pd.DataFrame,
    prices_frame: pd.DataFrame,
    spinoff: Spinoff,
    child_close: Callable[[str, pd.Timestamp], float | None] | None,
) -> SpinoffOutcome | None:
    """Correct the parent's appended return, or null the one cell.

    Returns None when there is no row to correct, which is the ordinary case for a
    parent outside tonight's panel. Two things null the cell rather than leaving the
    raw print in the fit, because a null is a hole the hygiene layer reports and the
    raw print is a number that is wrong: a child whose close cannot be read, and a
    record the rule cannot use at all (no ratio to apply). The second is checked
    before a single price is looked up, because there is nothing to compute with.
    """
    session = spinoff.ex_date
    parent = spinoff.parent
    if (session, parent) not in frame.index:
        return None
    raw = frame.loc[(session, parent), "r"]
    raw_value = None if pd.isna(raw) else float(raw)
    ratio = spinoff.child_per_parent
    if ratio is None:
        # The vendor's own record carried no usable ratio, so there is nothing to
        # compute with: the cell is nulled before a single price is looked up.
        _set_return(frame, session, parent, float("nan"))
        return SpinoffOutcome(spinoff, session, raw_value, None, None)
    previous = _close_before(prices_frame, parent, session)
    parent_close = _close_on(prices_frame, parent, session)
    child = _close_on(prices_frame, spinoff.child, session)
    if child is None and child_close is not None:
        child = child_close(spinoff.child, session)
    if child is None or parent_close is None or previous is None:
        _set_return(frame, session, parent, float("nan"))
        return SpinoffOutcome(spinoff, session, raw_value, None, None)
    # The record's ratio has to describe the same distribution the vendor's own
    # adjustment describes. When it does not, the record is not applied: the cell is
    # nulled and the disagreement is recorded, which is the CTVA shape - a number no
    # run can reproduce is a hole the hygiene layer reports, not a value to write.
    factor = split_factor_of(_cell(prices_frame, session, parent, "split_factor"))
    disagreement = distribution_disagreement(
        factor, float(ratio) * float(child), float(previous)
    )
    if disagreement is not None:
        _set_return(frame, session, parent, float("nan"))
        return SpinoffOutcome(
            spinoff,
            session,
            raw_value,
            None,
            float(child),
            disagreement=disagreement,
        )
    value = spinoff_return(
        parent_close=parent_close,
        child_close=float(child),
        child_per_parent=float(ratio),
        parent_previous_close=previous,
    )
    _set_return(frame, session, parent, value)
    return SpinoffOutcome(spinoff, session, raw_value, value, float(child))


def spinoff_flags(
    events: list[SpinoffOutcome], session: pd.Timestamp
) -> list[dict[str, Any]]:
    """One flag per spin-off applied to `session`, in the large-move shape.

    `return` is the raw print, because that is the move the threshold is about and
    the number the owner has to be able to find again; `adjusted_return` is what the
    row holds now. `explained_by` is "spinoff", so the message counts no unexplained
    move for a return the rule corrected.
    """
    out: list[dict[str, Any]] = []
    for event in events:
        if event.session != session or not event.raises_flag:
            continue
        label = event.spinoff.label
        if event.contradicted_by_the_factor:
            implied, by_factor = event.disagreement or (0.0, 0.0)
            label = (
                f"{label}, the record's ratio and the child's price say {implied:.1%} "
                f"of the parent was distributed and the vendor's own split factor "
                f"says {by_factor:.1%}, so the return was nulled"
            )
        elif event.unusable_record:
            label = f"{label}, so the return was nulled"
        elif event.missing_child:
            label = (
                f"{label}, the {event.spinoff.child} close is missing so the "
                f"return was nulled"
            )
        out.append(
            {
                "ticker": event.spinoff.parent,
                "return": event.raw_return,
                "adjusted_return": event.adjusted_return,
                "new_ticker": event.spinoff.child,
                "new_close": event.child_close,
                "explained_by": "spinoff",
                "flag": label,
            }
        )
    return out


def spinoff_rows(
    events: list[SpinoffOutcome], trade_date: pd.Timestamp
) -> list[dict[str, Any]]:
    """The appendix rows for the spin-offs applied to one session.

    `factor` is the child's shares per parent share, the slot a split's factor
    occupies, and `explained_by` says which of the two the row is. The
    cross-check ratio is null: a spin-off is not a back-adjustment, so there is
    nothing to cross-check it against.

    Only records that were applied get a row: a record whose rates cannot form a
    ratio has no factor to write, and nothing was applied with it. It is not
    silent - the flag carries it and the message names the parent - but it does not
    belong in a table of corporate actions the rule used.
    """
    stamp = pd.Timestamp(trade_date).date().isoformat()
    rows: list[dict[str, Any]] = []
    for event in events:
        ratio = event.spinoff.child_per_parent
        if ratio is None:
            continue
        rows.append(
            {
                "trade_date": stamp,
                "ticker": event.spinoff.parent,
                "effective_date": event.spinoff.ex_date.date().isoformat(),
                "factor": float(ratio),
                "source": event.spinoff.source,
                "cross_check_ratio": None,
                "explained_by": "spinoff",
                "new_ticker": event.spinoff.child,
                "source_rate": float(event.spinoff.source_rate),
                "new_rate": float(event.spinoff.new_rate),
            }
        )
    return rows


# The rate columns arrived after the table did, so a record written before them - or
# one read from a store that has not been migrated - carries a null where a rate
# belongs. The rates are informational: `factor` is what the rule applies.
DEFAULT_RATE = 1.0


def _rate(value: Any) -> float:
    """A stored rate, or the 1:1 default when the column is absent or null."""
    if value is None or pd.isna(value):
        return DEFAULT_RATE
    number = float(value)
    return number if math.isfinite(number) and number > 0 else DEFAULT_RATE


def spinoffs_from_rows(rows: pd.DataFrame) -> list[Spinoff]:
    """The spin-offs an appendix table records, read back as the rule's records.

    `spinoff_rows` is what writes them, so this is its reader and the two agree by
    construction: `factor` is the child's shares per parent share, `new_ticker` is the
    child and `effective_date` is the ex-date. A row `explained_by` something else is
    a split and is not a spin-off here, and a frame without the column at all reads as
    no records rather than as a table of splits: a rebuild that guessed would move
    returns nobody recorded.

    A row that names no child, or carries no usable factor, is kept with
    `unusable_reason` set rather than dropped. The parent's cell is then nulled by the
    rule that applies it, which is the point: a record that cannot be applied must not
    leave the raw print standing as if it were a return.
    """
    if rows is None or len(rows) == 0 or "explained_by" not in rows.columns:
        return []
    wanted = rows.loc[rows["explained_by"].astype(str) == "spinoff"]
    out: list[Spinoff] = []
    for row in wanted.to_dict("records"):
        parent = str(row.get("ticker") or "").strip()
        when = row.get("effective_date")
        if not parent or when is None or pd.isna(when):
            continue
        child = str(row.get("new_ticker") or "").strip()
        if is_derivative_line(child):
            # The same rule, for the records already in the appendix: a row whose
            # child is a warrant, unit or right is ignored by every reader, so a
            # rebuild (`recorded_spinoffs` -> `apply_recorded`) stops re-applying it
            # every evening. Nothing stored is edited or deleted by this; the row is
            # named in the log so the owner can delete it.
            logger.warning(
                "ignored a recorded spin-off for %s: %s is a warrant, unit or right "
                "line, not a spin-off child - the row should be deleted",
                parent,
                child,
            )
            continue
        factor = row.get("factor")
        usable = (
            factor is not None
            and not pd.isna(factor)
            and math.isfinite(float(factor))
            and float(factor) > 0
        )
        unusable: str | None = None
        if not child:
            unusable = "no child symbol"
        elif not usable:
            unusable = f"factor {factor!r} cannot form a share ratio"
        out.append(
            Spinoff(
                parent=parent,
                child=child,
                ex_date=_normalized(when),
                child_per_parent=None if unusable else float(factor),
                source_rate=_rate(row.get("source_rate")),
                new_rate=_rate(row.get("new_rate")),
                source=str(row.get("source") or SPINOFF_SOURCE),
                unusable_reason=unusable,
            )
        )
    return sorted(out, key=lambda spinoff: (spinoff.parent, spinoff.child))


def merger_return(
    target_previous_close: float,
    acquirer_close: float,
    acquirer_per_target: float,
    cash_per_share: float,
) -> float:
    """The target's total return across the merger's completion session.

    (acquirer_per_target x acquirer_close + cash_per_share) / target_previous_close - 1:
    the holder's shares convert into acquirer shares plus cash, so the consideration is
    what the session paid over the target's own prior close. Every input is a raw close
    on its own basis, and no stored row is involved.
    """
    if not math.isfinite(target_previous_close) or target_previous_close <= 0:
        raise ValueError("the target's previous close is not a usable price")
    if not math.isfinite(acquirer_close) or acquirer_close <= 0:
        raise ValueError("the acquirer's close is not a usable price")
    if not math.isfinite(acquirer_per_target) or acquirer_per_target <= 0:
        raise ValueError("the acquirer's shares per target share must be positive")
    if not math.isfinite(cash_per_share) or cash_per_share < 0:
        raise ValueError("the cash per share must be non-negative")
    return (
        float(acquirer_per_target) * float(acquirer_close) + float(cash_per_share)
    ) / float(target_previous_close) - 1.0


def _cash(value: Any) -> float:
    """A stored cash-per-share, or zero when the column is absent or null.

    The cash column arrived after the table did, so a record written before it - or
    read from a store that has not been migrated - carries a null where the cash leg
    belongs. Cash is informational to the ratio only in being added; a null is read
    as zero rather than as a reason to refuse the record.
    """
    if value is None or pd.isna(value):
        return 0.0
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else 0.0


def cash_merger_return(target_previous_close: float, cash_per_share: float) -> float:
    """The target's total return when the consideration is cash alone.

    cash_per_share / target_previous_close - 1: the holder receives that many dollars
    for each share instead of stock, so there is no acquirer close to read and no
    ratio to multiply. A cash-and-stock deal is priced by merger_return; this is the
    shape that has no acquirer at all, AES and TECH on 2026-12-02.
    """
    if not math.isfinite(target_previous_close) or target_previous_close <= 0:
        raise ValueError("the target's previous close is not a usable price")
    if not math.isfinite(cash_per_share) or cash_per_share <= 0:
        raise ValueError("the cash per share must be positive")
    return float(cash_per_share) / float(target_previous_close) - 1.0


def cash_consideration(shares: float, cash_per_share: float, side: str) -> float:
    """The cash one position receives on a cash-only conversion, signed by side.

    A long is paid: positive. A short is covered at the deal price, so the cash
    leaves the account: negative, and it is a debit of the same magnitude rather
    than a credit. The sign is the position's, so the caller never has to remember
    which way round it is.
    """
    if not math.isfinite(shares) or not math.isfinite(cash_per_share):
        raise ValueError("shares and cash per share must be finite")
    if cash_per_share <= 0:
        raise ValueError("the cash per share must be positive")
    magnitude = abs(float(shares)) * float(cash_per_share)
    side_word = str(side or "").strip().lower()
    if side_word not in ("long", "short"):
        raise ValueError("the side must be long or short")
    return magnitude if side_word == "long" else -magnitude


def _apply_merger(
    frame: pd.DataFrame, prices_frame: pd.DataFrame, merger: Merger
) -> MergerOutcome | None:
    """Write the target's completion-session return and null its later rows.

    A merger ends the target's series: there is one completion-session total return
    and no row after it, because the security stops printing and a later row would be
    a return nobody paid. Returns None when the frame carries no row for the target on
    the completion session. The return is nulled rather than guessed when the ratio or
    a close cannot be read, exactly as the other two shapes null.
    """
    session = merger.completion_date
    target = merger.target
    if (session, target) not in frame.index:
        return None
    raw = frame.loc[(session, target), "r"]
    raw_value = None if pd.isna(raw) else float(raw)
    ratio = merger.acquirer_per_target
    if ratio is None:
        _set_return(frame, session, target, float("nan"))
        return MergerOutcome(merger, session, raw_value, None, None)
    previous = _close_before(prices_frame, target, session)
    if merger.cash_only:
        # No acquirer line to read: the consideration is cash and the prior close.
        if previous is None:
            _set_return(frame, session, target, float("nan"))
            return MergerOutcome(merger, session, raw_value, None, None)
        value = cash_merger_return(previous, float(merger.cash_per_share))
        _set_return(frame, session, target, value)
        nulled = 0
        for date, ticker in frame.index:
            if ticker == target and pd.Timestamp(date) > session:
                _set_return(frame, date, ticker, float("nan"))
                nulled += 1
        return MergerOutcome(merger, session, raw_value, value, None, nulled)
    acquirer = _close_on(prices_frame, merger.acquirer, session)
    if previous is None or acquirer is None:
        _set_return(frame, session, target, float("nan"))
        return MergerOutcome(merger, session, raw_value, None, None)
    value = merger_return(
        target_previous_close=previous,
        acquirer_close=acquirer,
        acquirer_per_target=float(ratio),
        cash_per_share=float(merger.cash_per_share),
    )
    _set_return(frame, session, target, value)
    nulled_after = 0
    for date, ticker in frame.index:
        if ticker == target and pd.Timestamp(date) > session:
            _set_return(frame, date, ticker, float("nan"))
            nulled_after += 1
    return MergerOutcome(
        merger, session, raw_value, value, float(acquirer), nulled_after
    )


def merger_flags(
    events: list[MergerOutcome], session: pd.Timestamp
) -> list[dict[str, Any]]:
    """One flag per merger applied to one session, in the large-move shape.

    return is the raw print (a NaN for a name whose close disappeared), and
    adjusted_return is what the row holds now. explained_by is "merger".
    """
    out: list[dict[str, Any]] = []
    for event in events:
        if event.session != session or not event.raises_flag:
            continue
        label = event.merger.label
        if event.unusable_record:
            label = f"{label}, so the return was nulled"
        elif event.missing_close:
            label = f"{label}, a close is missing so the return was nulled"
        out.append(
            {
                "ticker": event.merger.target,
                "return": event.raw_return,
                "adjusted_return": event.adjusted_return,
                "new_ticker": (
                    None if event.merger.cash_only else event.merger.acquirer
                ),
                "new_close": event.acquirer_close,
                "explained_by": "merger",
                "flag": label,
            }
        )
    return out


def merger_rows(
    events: list[MergerOutcome], trade_date: pd.Timestamp
) -> list[dict[str, Any]]:
    """The appendix rows for the mergers applied to one session.

    factor is the acquirer's shares per target share, new_ticker is the acquirer and
    cash_per_share is the cash leg. Only records that were applied get a row.
    """
    stamp = pd.Timestamp(trade_date).date().isoformat()
    rows: list[dict[str, Any]] = []
    for event in events:
        ratio = event.merger.acquirer_per_target
        if ratio is None:
            continue
        rows.append(
            {
                "trade_date": stamp,
                "ticker": event.merger.target,
                "effective_date": event.merger.completion_date.date().isoformat(),
                "factor": float(ratio),
                "source": event.merger.source,
                "cross_check_ratio": None,
                "explained_by": "merger",
                "new_ticker": (
                    None if event.merger.cash_only else event.merger.acquirer
                ),
                "source_rate": 1.0,
                "new_rate": float(ratio),
                "cash_per_share": float(event.merger.cash_per_share),
            }
        )
    return rows


def mergers_from_rows(rows: pd.DataFrame) -> list[Merger]:
    """The mergers an appendix table records, read back as the rule's records.

    merger_rows writes them, so this is its reader and the two agree by construction:
    factor is the acquirer's shares per target share, new_ticker is the acquirer,
    effective_date is the completion date and cash_per_share is the cash leg. A row
    explained_by something else is a split or a spin-off and is not a merger here, and
    a frame without the column at all reads as no records.
    """
    if rows is None or len(rows) == 0 or "explained_by" not in rows.columns:
        return []
    wanted = rows.loc[rows["explained_by"].astype(str) == "merger"]
    out: list[Merger] = []
    for row in wanted.to_dict("records"):
        target = str(row.get("ticker") or "").strip()
        when = row.get("effective_date")
        if not target or when is None or pd.isna(when):
            continue
        acquirer = str(row.get("new_ticker") or "").strip()
        factor = row.get("factor")
        cash_leg = _cash(row.get("cash_per_share"))
        no_ratio = (
            factor is None
            or pd.isna(factor)
            or not math.isfinite(float(factor))
            or float(factor) <= 0
        )
        if not acquirer and cash_leg > 0 and no_ratio:
            # Bought for cash: no acquirer symbol and no share ratio, which is a
            # shape the rule prices from the cash leg and the prior close alone.
            out.append(
                Merger(
                    target=target,
                    acquirer="",
                    completion_date=_normalized(when),
                    acquirer_per_target=0.0,
                    cash_per_share=cash_leg,
                    source=str(row.get("source") or MERGER_SOURCE),
                    unusable_reason=None,
                )
            )
            continue
        usable = (
            factor is not None
            and not pd.isna(factor)
            and math.isfinite(float(factor))
            and float(factor) > 0
        )
        unusable: str | None = None
        if not acquirer:
            unusable = "no acquirer symbol"
        elif not usable:
            unusable = f"factor {factor!r} cannot form a share ratio"
        out.append(
            Merger(
                target=target,
                acquirer=acquirer,
                completion_date=_normalized(when),
                acquirer_per_target=None if unusable else float(factor),
                cash_per_share=_cash(row.get("cash_per_share")),
                source=str(row.get("source") or MERGER_SOURCE),
                unusable_reason=unusable,
            )
        )
    return sorted(out, key=lambda merger: (merger.target, merger.acquirer))


def apply_recorded_mergers(
    frame: pd.DataFrame, prices_frame: pd.DataFrame, mergers: list[Merger]
) -> list[MergerOutcome]:
    """Re-apply recorded mergers to a frame the rebuild has just recomputed.

    The same reasoning as apply_recorded for spin-offs: neither price vendor adjusts
    history for a merger, so the completion-session total return has to be put back
    from its record on every rebuild, and the target's later rows have to be nulled so
    the fit never reads a return from a security that stopped trading.
    """
    out: list[MergerOutcome] = []
    for merger in mergers:
        outcome = _apply_merger(frame, prices_frame, merger)
        if outcome is not None:
            out.append(outcome)
    return out


def apply_recorded(
    frame: pd.DataFrame, prices_frame: pd.DataFrame, spinoffs: list[Spinoff]
) -> list[SpinoffOutcome]:
    """Re-apply recorded spin-offs to a frame the rebuild has just recomputed.

    The append path corrects the session it appends. `extend_returns` recomputes every
    session from the stored prices, and neither vendor adjusts history for a spin-off,
    so the correction is gone the next evening unless it is re-applied from its record.
    That is what this is for.

    Nothing is read back from the frame, so calling it twice writes the same number:
    the record's factor and the stored closes are the whole input. An event whose child
    close cannot be read nulls that one cell, exactly as the append path does, because
    the raw print is the number the correction exists to remove - a hole is reported by
    the hygiene layer and a wrong return is not.
    """
    out: list[SpinoffOutcome] = []
    for spinoff in spinoffs:
        outcome = _apply_spinoff(frame, prices_frame, spinoff, None)
        if outcome is not None:
            out.append(outcome)
    return out


def describe_spinoffs(events: list[SpinoffOutcome]) -> list[str]:
    """`spinoff: CTVA -> VYLR 1:1 applied` per applied spin-off, for the message."""
    return [event.spinoff.label for event in events if event.spinoff.applicable]


def missing_child_notes(events: list[SpinoffOutcome]) -> list[str]:
    """`VYLR (CTVA)` per spin-off whose child close could not be read."""
    return [
        f"{event.spinoff.child} ({event.spinoff.parent})"
        for event in events
        if event.missing_child
    ]


def unusable_spinoff_notes(events: list[SpinoffOutcome]) -> list[str]:
    """`CTVA (no child symbol)` per record whose own fields could not be used.

    The parent is named because the parent is the row that was nulled, and the
    reason is named because "we could not use it" is not something the owner can
    take to the vendor.
    """
    return [
        f"{event.spinoff.parent} ({event.spinoff.unusable_reason})"
        for event in events
        if event.unusable_record
    ]


def resolve_spinoffs(
    sessions: list[pd.Timestamp],
    universe: list[str],
    prices_frame: pd.DataFrame,
    fetcher: Callable[[list[str], pd.Timestamp], list[dict[str, Any]]] | None = None,
    child_closes_fetcher: (
        Callable[[list[str], pd.Timestamp], dict[str, float]] | None
    ) = None,
) -> tuple[dict[pd.Timestamp, list[Spinoff]], dict[tuple[str, pd.Timestamp], float]]:
    """The spin-offs of each appended session, and the child closes we lack.

    A child the panel already prices costs no request at all, which is the common
    case: the run's universe carries the spun-off ticker from the session it starts
    trading. The ones it does not price are asked for together, one request per
    session, because the alternative is a nulled return for a name the vendor can
    answer for.
    """
    found: dict[pd.Timestamp, list[Spinoff]] = {
        session: vendor_spinoffs(session, universe, fetcher=fetcher)
        for session in sessions
    }
    fetched: dict[tuple[str, pd.Timestamp], float] = {}
    for session, spinoffs in sorted(found.items()):
        children = sorted(
            {
                spinoff.child
                for spinoff in spinoffs
                if _close_on(prices_frame, spinoff.child, session) is None
            }
        )
        if not children:
            continue
        values = (child_closes_fetcher or _default_child_closes)(children, session)
        for name, value in (values or {}).items():
            fetched[(str(name), session)] = float(value)
    return found, fetched


def _default_child_closes(
    symbols: list[str], session: pd.Timestamp
) -> dict[str, float]:
    """The children's raw closes for one session, from the vendor."""
    from live import alpaca  # noqa: PLC0415 - the vendor, imported late

    return alpaca.closes_on(symbols, session)


def child_close_lookup(
    prices_frame: pd.DataFrame, fetched: dict[tuple[str, pd.Timestamp], float]
) -> Callable[[str, pd.Timestamp], float | None]:
    """A lookup that prefers the panel and falls back to what was fetched."""

    def lookup(child: str, session: pd.Timestamp) -> float | None:
        value = _close_on(prices_frame, child, session)
        if value is not None:
            return value
        return fetched.get((str(child), pd.Timestamp(session)))

    return lookup


def adjusted_returns_for_session(
    raw_closes: pd.Series, previous_closes: pd.Series, splits: list[Split]
) -> pd.Series:
    """The raw-close returns of one session, with the factor applied per split.

    This is what replaces the back-adjusted arithmetic for the affected tickers on
    the appended session. Every other ticker keeps the vendor's own adjusted
    return, and no stored row is touched.
    """
    out: dict[str, float] = {}
    for split in splits:
        ticker = split.ticker
        if ticker not in raw_closes.index or ticker not in previous_closes.index:
            continue
        out[ticker] = adjusted_return(
            close_t=float(raw_closes[ticker]),
            factor=float(split.factor),
            close_previous=float(previous_closes[ticker]),
        )
    return pd.Series(out, dtype=float)


CROSS_CHECK_MOVE = 0.10
MAX_CROSS_CHECKS = 30


@dataclass(frozen=True)
class Suspended:
    """A name dropped for one session because nothing explains its vendor print.

    Either the vendor restated a stored session's adjusted close by a ratio that
    neither a split record nor a recorded spin-off explains (`ratio`), or the vendor
    returned no adjusted close at all to cross-check against (`reason`, with `ratio`
    left `None`). The print cannot be priced, the name cannot be sized on a return
    nobody can account for, and stopping the evening would leave the whole book
    unheld for one name's data. So the name is dropped for that session only: its
    close is nulled in the prices artifact before the evening sizes, which the run
    already reports as a name with no price, and this record is what tells the
    reader which name, which session and which ratio or reason.
    """

    ticker: str
    session: pd.Timestamp
    ratio: float | None = None
    reason: str | None = None

    def describe(self) -> str:
        if self.reason is not None:
            return f"{self.ticker} dropped for {self.session.date()}: {self.reason}"
        return (
            f"{self.ticker} dropped for {self.session.date()}: the vendor "
            f"back-adjusted the print (ratio {self.ratio:.6f}) and no split record or "
            "recorded spin-off explains it"
        )


@dataclass
class Outcome:
    """What the append path did, for the run's record and for its message."""

    returns: pd.DataFrame
    splits: list[Split]
    ratios: dict[str, float]
    flags: list[dict[str, Any]]
    cross_checked: list[str]
    sessions: list[pd.Timestamp]
    # The names the request cap stopped the cross-check from reaching. Never an
    # error, and never invisible: the run records them and the message says so.
    unchecked: list[str]
    # The spin-offs applied to the appended sessions, one record per parent row the
    # rule corrected (or nulled, when the child's close could not be read).
    spinoffs: list[SpinoffOutcome] = field(default_factory=list)
    # The line the evening's message carries when the vendor read behind those
    # records did not answer. Never an error and never silent: the run goes on with
    # the raw prints in place, and the owner is told which session is unverified.
    lookup_failure: str | None = None
    # The names dropped for a session because nothing explains their vendor print.
    # Never an error and never silent: the name, its session and its ratio travel to
    # the manifest and to the message, and the name is out of the book for that night.
    suspended: list[Suspended] = field(default_factory=list)


def appended_sessions(
    frame: pd.DataFrame, since: pd.Timestamp | None
) -> list[pd.Timestamp]:
    """The sessions in `frame` newer than the last one already held."""
    dates = {pd.Timestamp(d) for d in frame.index.get_level_values("date").unique()}
    if since is None:
        return sorted(dates)
    floor = pd.Timestamp(since)
    return sorted(date for date in dates if date > floor)


def split_factor_of(value: Any) -> float | None:
    """The factor when the vendor's column marks a split, else None.

    The vendor writes `0.0` for a session with no split and `NaN` for one it has no
    row for, both of which mean none; `1.0` is not a split either; and a negative or
    non-finite value cannot be a share ratio. Everything else is the factor, in new
    shares per old share, which is how `2.0` sits on APH's 2026-09-03 row beside the
    raw close that halves the next session.
    """
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):  # pragma: no cover - a non-scalar cell
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0 or abs(number - 1.0) <= 1e-9:
        return None
    return number


def _cell(
    prices_frame: pd.DataFrame, session: pd.Timestamp, ticker: str, column: str
) -> Any:
    """One cell of the price frame, or None when there is no such row."""
    try:
        return prices_frame.loc[(session, ticker), column]
    except (KeyError, IndexError):
        return None


def split_flag_tickers(prices_frame: pd.DataFrame, session: pd.Timestamp) -> list[str]:
    """Tickers the vendor's own action column marks as splitting on this session.

    `raw/prices.parquet` carries the vendor's `split_factor` per row, so the primary
    detection needs no request at all: every split the vendor reports for the
    sessions being appended is already visible in the frame.
    """
    if "split_factor" not in prices_frame.columns:
        return []
    dates = prices_frame.index.get_level_values("date")
    if session not in set(dates):
        return []
    block = prices_frame.loc[session]
    if "split_factor" not in getattr(block, "columns", []):
        return []
    flagged: list[str] = []
    for ticker, value in block["split_factor"].items():
        if split_factor_of(value) is not None:
            flagged.append(str(ticker))
    return sorted(flagged)


def _stored_pair(
    prices_frame: pd.DataFrame, ticker: str, session: pd.Timestamp
) -> tuple[pd.Timestamp | None, float | None, float | None]:
    """The last stored session before `session` with a close, and both its values.

    Returns the date, that session's raw close and its adjusted close. The raw
    close is what a split-adjusted return divides by; the adjusted close is what
    the cross-check compares against a refetch, because only a corporate action
    moves it.
    """
    tickers = prices_frame.index.get_level_values("ticker")
    if ticker not in set(tickers):
        return None, None, None
    block = prices_frame.xs(ticker, level="ticker")
    earlier = block.loc[block.index < session]
    if earlier.empty:
        return None, None, None
    earlier = earlier.dropna(subset=["close"])
    if earlier.empty:
        return None, None, None
    when = pd.Timestamp(earlier.index[-1])
    row = earlier.iloc[-1]
    adjusted = row.get("adj_close")
    return when, float(row["close"]), None if pd.isna(adjusted) else float(adjusted)


def _close_on(
    prices_frame: pd.DataFrame, ticker: str, session: pd.Timestamp
) -> float | None:
    """One session's raw close for one ticker, or None when that row is not there.

    The ticker and the session are asked for together. Asked for apart, a name the
    panel prices on other sessions and not on this one passes both checks and then
    raises on the lookup, which is the difference between a nulled cell and a stopped
    run - the case the missing-close rule exists for.
    """
    if (session, ticker) not in prices_frame.index:
        return None
    value = prices_frame.loc[(session, ticker), "close"]
    if value is None or pd.isna(value):
        return None
    return float(value)


def _default_refetch(ticker: str, session: pd.Timestamp) -> float | None:
    """The vendor's adjusted close for one session, refetched today.

    `None` when the vendor has no row for the session: the caller drops the name
    for that session rather than stopping the evening on one name's silence.
    """
    import yfinance as yf  # noqa: PLC0415 - the vendor, imported late

    start = pd.Timestamp(session).date().isoformat()
    end = (pd.Timestamp(session) + pd.Timedelta(days=1)).date().isoformat()
    history = yf.Ticker(ticker).history(start=start, end=end, auto_adjust=True)
    if history.empty:
        return None
    return float(history["Close"].iloc[0])


def cross_check_note(ticker: str, session: pd.Timestamp, exc: BaseException) -> str:
    """The line that stops the evening when the cross-check could not run.

    Named first as the run's own failure, because a failed run's detail is cut to
    200 characters and the type and reason are what a reader acts on; the ticker
    and session are what they go and look at.
    """
    return (
        "the vendor cross-check could not run, nothing was traded: it raised for "
        f"{ticker} on {pd.Timestamp(session).date()} "
        f"({type(exc).__name__}: {exc}); with the corporate-actions read failed "
        "too, nothing can tell a corrected session from a raw print"
    )


def cap_note(unchecked: list[str]) -> str:
    """The line that says the cap was hit, or an empty string.

    It is never an error: the names are still flagged, and a move above 40% is
    still reported. What it must never be is invisible.
    """
    if not unchecked:
        return ""
    return (
        f"cross-check capped: {len(unchecked)} unchecked ({', '.join(unchecked[:5])})"
    )


def _check_one(
    ticker: str,
    session: pd.Timestamp,
    prices_frame: pd.DataFrame,
    split_fetcher: Callable[[str], Any] | None,
    close_fetcher: Callable[[str, pd.Timestamp], float | None] | None,
    patch: bool,
    frame: pd.DataFrame,
    *,
    explained_by_spinoff: bool = False,
) -> tuple[Split | None, float | None, bool, Suspended | None]:
    """Cross-check one ticker against the vendor and resolve what it means.

    Returns the split (when there is one), the ratio and whether a request was
    spent. A ratio away from 1 that no record explains stops the run, naming the
    ticker, rather than being guessed at. A ticker the vendor's own column flags is
    resolved first, so a split is recorded even when the session before it has no
    close to compute a return against.

    `explained_by_spinoff` is the one exception, and it is not a loosening: a
    spin-off back-adjusts the vendor's history exactly like a split does, and the
    vendor reports no `split_factor` for it, so a parent whose recorded spin-off is
    the reason for the move would otherwise stop the run. CTVA on 2026-10-01 is
    that case - 77.65 to 12.57, a ratio of 0.150038 with no split record anywhere,
    because the holder was given a VYLR share worth 68.26 rather than because the
    shares were divided. The correction is not skipped: the spin-off pass computes
    the parent's true return from the parent's and the child's closes on the same
    session, and this path only declines to call the adjustment a split.
    """
    factor = split_factor_of(_cell(prices_frame, session, ticker, "split_factor"))
    when, previous_close, stored_adjusted = _stored_pair(prices_frame, ticker, session)
    records = vendor_splits(ticker, fetcher=split_fetcher) if factor is not None else []
    ratio: float | None = None
    # A split fetch is a request too: a ticker whose split factor flags it is
    # checked even when there is no stored adjusted close to refetch against, so
    # the watched pass must not re-check it and count it twice.
    spent = factor is not None
    if stored_adjusted is not None:
        refetched = (
            _default_refetch(ticker, when)
            if close_fetcher is None
            else close_fetcher(ticker, when)
        )
        spent = True
        if refetched is None:
            logger.warning(
                "%s: the vendor returned no adjusted close for %s; the name is "
                "dropped for that session",
                ticker,
                None if when is None else when.date(),
            )
            return (
                None,
                None,
                spent,
                Suspended(
                    ticker=ticker,
                    session=session,
                    reason="the vendor returned no adjusted close to cross-check",
                ),
            )
        ratio = cross_check_ratio(stored_adjusted, float(refetched))
    if ratio is not None and abs(ratio - 1.0) > CROSS_CHECK_TOLERANCE:
        if explained_by_spinoff and not records:
            # The move is the recorded spin-off's, and the return it really implies
            # is computed from the child's close in the pass below.
            return None, ratio, spent, None
        if not records:
            # Nothing explains this print: no split record, and no recorded spin-off
            # for this ticker on this session. The name is dropped for the session
            # rather than priced on a return nobody can account for, and rather than
            # stopping an evening that has a whole book to hold.
            logger.warning(
                "%s: the vendor back-adjusted the %s print (ratio %.6f) and no split "
                "record or recorded spin-off explains it; the name is dropped for "
                "that session",
                ticker,
                session.date(),
                ratio,
            )
            return (
                None,
                ratio,
                spent,
                Suspended(ticker=ticker, session=session, ratio=ratio),
            )
        split = resolve_split(ticker, ratio, records, session=session)
    elif factor is not None:
        near = [
            record
            for record in records
            if record.effective_date >= session - pd.Timedelta(days=SPLIT_LOOKBACK_DAYS)
        ]
        if not near:
            logger.warning(
                "%s: the vendor's split factor %g on %s has no split record behind "
                "it; the name is dropped for that session",
                ticker,
                factor,
                session.date(),
            )
            return (
                None,
                None,
                spent,
                Suspended(
                    ticker=ticker,
                    session=session,
                    reason="the vendor's split factor has no split record behind it",
                ),
            )
        split = near[-1]
    else:
        return None, ratio, spent, None
    if split is None:
        return None, ratio, spent, None
    if patch and previous_close is not None and (session, ticker) in frame.index:
        today = _close_on(prices_frame, ticker, session)
        if today is not None:
            _set_return(
                frame,
                session,
                ticker,
                adjusted_return(
                    close_t=today, factor=split.factor, close_previous=previous_close
                ),
            )
    return split, ratio, spent, None


def apply_to_append(
    returns_frame: pd.DataFrame,
    prices_frame: pd.DataFrame,
    since: pd.Timestamp | None,
    split_fetcher: Callable[[str], Any] | None = None,
    close_fetcher: Callable[[str, pd.Timestamp], float | None] | None = None,
    max_cross_checks: int = MAX_CROSS_CHECKS,
    spinoffs: dict[pd.Timestamp, list[Spinoff]] | None = None,
    child_close: Callable[[str, pd.Timestamp], float | None] | None = None,
    carry: Sequence[str] = (),
    record_unavailable: str | None = None,
) -> Outcome:
    """Apply the corporate-actions rule to the sessions this run is appending.

    Two passes over each appended session. The vendor's own `split_factor` column
    names the tickers that split, which costs no request; then the tickers whose
    appended move is large are cross-checked as well, which is the only cover for a
    split the vendor restates without reporting. Both paths start from a refetch of
    the last stored session's adjusted close, and a ratio no record explains stops
    the run before any artifact is written.

    Spin-offs are the third pass and a different animal: they are not detected from
    the frame at all, they are handed in per session as the vendor's own records,
    and the parent's return is computed from the parent's and the child's raw closes
    plus the share ratio. `child_close` is where a child the panel does not price is
    read from. Neither of the two things that can go wrong here stops the run: a
    child close that cannot be read, and a record the rule cannot use at all, each
    null that one cell, and the message names the name and the reason.

    `record_unavailable` is the evening's own record read failing. The run goes on,
    but the only thing that can clear a move is then the vendor cross-check, so
    every name in the appended sessions past `CROSS_CHECK_MOVE` that the cross-check
    did not answer for is dropped for its session. A cross-check that cannot run at
    all while the record is unreadable is the one case that stops the run
    (`CrossCheckUnavailable`): there is nothing left that can tell a corrected
    session from a raw print.
    """
    sessions = appended_sessions(returns_frame, since)
    if not sessions:
        return Outcome(returns_frame, [], {}, [], [], [], [])
    splits: list[Split] = []
    ratios: dict[str, float] = {}
    cross_checked: list[str] = []
    suspended: list[Suspended] = []
    events: list[SpinoffOutcome] = []
    frame = returns_frame
    for session in sessions:
        explained = {event.parent for event in (spinoffs or {}).get(session, [])}
        # The names the vendor answered for on this session, and the names dropped
        # for it. The first is what can clear a move when the record is unreadable;
        # the second keeps a name from being suspended twice.
        cleared_here: set[str] = set()
        dropped_here: set[str] = set()
        for ticker in split_flag_tickers(prices_frame, session):
            try:
                split, ratio, spent, dropped = _check_one(
                    ticker,
                    session,
                    prices_frame,
                    split_fetcher,
                    close_fetcher,
                    True,
                    frame,
                    explained_by_spinoff=ticker in explained,
                )
            except Exception as exc:  # noqa: BLE001 - the last guard stops the run
                raise CrossCheckUnavailable(
                    cross_check_note(ticker, session, exc)
                ) from exc
            if ratio is not None:
                ratios[ticker] = ratio
            if spent:
                cross_checked.append(ticker)
            if ratio is not None and dropped is None:
                cleared_here.add(ticker)
            if split is not None:
                splits.append(split)
            if dropped is not None:
                dropped_here.add(ticker)
                suspended.append(dropped)
        for spinoff in (spinoffs or {}).get(session, []):
            event = _apply_spinoff(frame, prices_frame, spinoff, child_close)
            if event is not None:
                events.append(event)
        if session not in frame.index:
            continue
        row = frame.loc[session, "r"]
        watched = [
            str(ticker)
            for ticker, value in row.items()
            if not pd.isna(value) and abs(float(value)) > CROSS_CHECK_MOVE
        ]
        if session == sessions[-1]:
            # The names the last close's cap could not reach are asked first on this
            # session, which is the one whose move was left unchecked. They are put
            # ahead of the watched list rather than appended, because the budget is
            # spent in order.
            watched = list(
                dict.fromkeys(
                    [
                        str(ticker)
                        for ticker in carry
                        if str(ticker) in row.index and str(ticker) not in cross_checked
                    ]
                    + watched
                )
            )
        for ticker in watched[:max_cross_checks]:
            if ticker in cross_checked:
                continue
            try:
                split, ratio, spent, dropped = _check_one(
                    ticker,
                    session,
                    prices_frame,
                    split_fetcher,
                    close_fetcher,
                    False,
                    frame,
                    explained_by_spinoff=ticker in explained,
                )
            except Exception as exc:  # noqa: BLE001 - the last guard stops the run
                raise CrossCheckUnavailable(
                    cross_check_note(ticker, session, exc)
                ) from exc
            if ratio is not None:
                ratios[ticker] = ratio
            if spent:
                cross_checked.append(ticker)
            if ratio is not None and dropped is None:
                cleared_here.add(ticker)
            if dropped is not None:
                dropped_here.add(ticker)
                suspended.append(dropped)
        if record_unavailable:
            # Nothing explains a move tonight: the record that does could not be
            # read. So the cross-check's own answer is the only clearance, and a
            # name past the threshold it did not clear - because the cap did not
            # reach it, or because there was no stored pair to refetch - is out of
            # the book for this session. The evening still runs; this is the price.
            for name, value in row.items():
                ticker = str(name)
                if pd.isna(value) or abs(float(value)) <= CROSS_CHECK_MOVE:
                    continue
                if ticker in cleared_here or ticker in dropped_here:
                    continue
                suspended.append(
                    Suspended(
                        ticker=ticker,
                        session=session,
                        reason=(
                            "corporate actions were unavailable and the vendor "
                            "cross-check did not clear the move"
                        ),
                    )
                )
                dropped_here.add(ticker)
    last = sessions[-1]
    tail = frame.loc[last, "r"] if last in frame.index else pd.Series(dtype=float)
    # Its own name: inside the session loop `explained` is the set of parents whose
    # record explains a ticker, and this is the move-to-label map `flag_large_moves`
    # annotates flags with. One name for two shapes is how the two readers drift.
    explained_moves = {split.ticker: describe([split]) for split in splits}
    explained_moves.update(
        {
            event.spinoff.parent: event.spinoff.label
            for event in events
            if event.session == last and event.spinoff.applicable
        }
    )
    flags = flag_large_moves(tail, explained=explained_moves)
    # The spin-off's own flag replaces whatever the post-correction move produced for
    # that name, because the print worth recording is the one the rule replaced.
    corrected = {event.spinoff.parent for event in events if event.session == last}
    flags = [flag for flag in flags if flag["ticker"] not in corrected]
    flags.extend(spinoff_flags(events, last))
    flags.sort(key=lambda flag: abs(flag.get("return") or 0.0), reverse=True)
    watched_last = [
        str(ticker)
        for ticker, value in tail.items()
        if not pd.isna(value) and abs(float(value)) > CROSS_CHECK_MOVE
    ]
    # The names tonight's budget could not reach last time are asked first this time,
    # because the cap bounds the requests and not the question: a name carried from
    # yesterday is still in the panel, and the check that matters is the one on the
    # session where it moved. Carrying them forward is what makes the cap a delay
    # rather than a hole. `unchecked` is recomputed below from the same list, so a
    # carried name that is answered tonight leaves it.
    carried_in = [
        str(ticker)
        for ticker in carry
        if str(ticker) in tail.index and str(ticker) not in cross_checked
    ]
    watched_last = list(dict.fromkeys([*carried_in, *watched_last]))
    unchecked = [ticker for ticker in watched_last if ticker not in cross_checked]
    return Outcome(
        frame,
        splits,
        ratios,
        flags,
        cross_checked,
        sessions,
        unchecked,
        events,
        suspended=suspended,
    )


def lookup_failure_note(sessions: list[pd.Timestamp], exc: BaseException) -> str:
    """The line the evening's message carries when the vendor read failed.

    The session is named because the moves nothing checked are on that session, and
    that is the one thing a person has to look at by hand tomorrow: the 40% flag
    still names the print, but no record explains it. The error type is named rather
    than its message, because a transport failure's message is a URL.
    """
    days = [str(pd.Timestamp(session).date()) for session in sessions]
    which = "this session" if len(days) == 1 else "these sessions"
    return (
        f"Spin-off lookup failed for {', '.join(days)}: {type(exc).__name__}; "
        f"large moves on {which} are unverified."
    )


def apply_to_artifact(
    data_root: Any,
    since: pd.Timestamp | None,
    split_fetcher: Callable[[str], Any] | None = None,
    close_fetcher: Callable[[str, pd.Timestamp], float | None] | None = None,
    max_cross_checks: int = MAX_CROSS_CHECKS,
    spinoff_fetcher: (
        Callable[[list[str], pd.Timestamp], list[dict[str, Any]]] | None
    ) = None,
    child_closes_fetcher: (
        Callable[[list[str], pd.Timestamp], dict[str, float]] | None
    ) = None,
    carry: Sequence[str] = (),
    record_unavailable: str | None = None,
) -> Outcome:
    """Apply the rule to the artifact's appended sessions and write it back.

    Only the sessions this run appended are touched, and inside them only the
    tickers a corporate action moved, so every stored row keeps its value. The
    frame is written back only when a split or a spin-off was actually applied,
    which is what keeps an ordinary evening's artifact byte-identical.

    The spin-off request is the one thing here that can fail without the run
    failing: a vendor read that raises is logged and the rule is skipped for that
    session, which leaves the raw print in place where the 40% flag names it as an
    unexplained large move. That is the same position the loop was in before this
    rule existed, and it is visible rather than silent.

    `record_unavailable` says the evening's own corporate-actions read failed. The
    rule still runs - the vendor split records and the cross-check do not need the
    store - and the names nothing cleared are nulled in the price artifact here,
    which is what takes them out of tonight's book. `CrossCheckUnavailable` is the
    one raise that leaves this function: the cross-check is the only guard left
    when the record is unreadable, so its failure stops the evening.
    """
    from pathlib import Path

    root = Path(data_root)
    returns_path = root / "processed" / "returns.parquet"
    frame = pd.read_parquet(returns_path)
    prices_frame = pd.read_parquet(
        root / "raw" / "prices.parquet", columns=["close", "adj_close", "split_factor"]
    )
    sessions = appended_sessions(frame, since)
    found: dict[pd.Timestamp, list[Spinoff]] = {}
    fetched: dict[tuple[str, pd.Timestamp], float] = {}
    lookup_failure: str | None = None
    if sessions:
        universe = sorted(
            {str(ticker) for ticker in prices_frame.index.get_level_values("ticker")}
        )
        try:
            found, fetched = resolve_spinoffs(
                sessions,
                universe,
                prices_frame,
                fetcher=spinoff_fetcher,
                child_closes_fetcher=child_closes_fetcher,
            )
        except Exception as exc:  # noqa: BLE001 - a read that may fail, named
            lookup_failure = lookup_failure_note(sessions, exc)
            logger.warning(
                "could not read the vendor's spin-offs for %s: %s: %s",
                ", ".join(str(session.date()) for session in sessions),
                type(exc).__name__,
                exc,
            )
            found, fetched = {}, {}
    outcome = apply_to_append(
        frame,
        prices_frame,
        since,
        split_fetcher=split_fetcher,
        close_fetcher=close_fetcher,
        max_cross_checks=max_cross_checks,
        spinoffs=found,
        child_close=child_close_lookup(prices_frame, fetched),
        record_unavailable=record_unavailable,
    )
    if lookup_failure is not None:
        # Carried on the outcome even though the rule went on. The run is not the
        # vendo error's problem to solve by refusing to price the book, and a
        # session whose large moves nothing checked is not something to leave out
        # of the message either.
        outcome = replace(outcome, lookup_failure=lookup_failure)
    if outcome.splits or outcome.spinoffs:
        outcome.returns.to_parquet(returns_path)
    if outcome.suspended:
        # A name whose print nothing explains is dropped for this session, and the
        # drop has to reach the step that sizes the book. Nulling its close in the
        # prices artifact is what does it: `live/evening_job.py` already refuses to
        # size a name with no close, records it as `dropped_no_price` on the manifest
        # and names it in the message, so the exclusion needs no new path and no new
        # rule. Nothing else about the row moves; the vendor's own value is in the
        # `Suspended` record beside the ratio that made it unusable.
        _suspend_in_prices(root / "raw" / "prices.parquet", outcome.suspended)
    return outcome


def _suspend_in_prices(path: Any, suspended: list[Suspended]) -> None:
    """Null the close and the adjusted close of the names dropped for a session."""
    from pathlib import Path as _Path

    target = _Path(path)
    frame = pd.read_parquet(target)
    touched: list[str] = []
    for record in suspended:
        key = (pd.Timestamp(record.session), str(record.ticker))
        if key in frame.index:
            frame.loc[key, ["close", "adj_close"]] = float("nan")
            touched.append(record.describe())
    if touched:
        frame.to_parquet(target)
        logger.warning(
            "%d name(s) dropped for the session and nulled in the price artifact: %s",
            len(touched),
            "; ".join(touched),
        )


def cumulative_factor(splits: list[Split], since: pd.Timestamp) -> float:
    """The factor to apply to a price level read from before `since`.

    For a consumer that reads *levels* across the seam. Returns do not need it:
    they are computed within each basis.
    """
    factor = 1.0
    floor = pd.Timestamp(since)
    for split in splits:
        if split.effective_date > floor:
            factor *= float(split.factor)
    return factor


def shares_basis_factor(
    newest_share_date: pd.Timestamp | None, split: Split | None
) -> float:
    """The factor to apply to a share count, or 1.0 when it is already restated.

    The lag is detected by date: while the newest stored count predates the
    split's effective date the count is on the old basis and the factor applies.
    Nothing is inferred from the size of the number.
    """
    if split is None or newest_share_date is None or pd.isna(newest_share_date):
        return 1.0
    newest = pd.Timestamp(newest_share_date)
    return 1.0 if newest >= split.effective_date else float(split.factor)


def held_notional_across_split(prior_notional: float) -> float:
    """A held position's notional across a split: unchanged.

    The broker doubles the share count and halves the price, so the money is the
    same. Rebuilding the position from the share count would double the trade.
    """
    return float(prior_notional)


def held_shares_across_split(prior_shares: float, factor: float) -> float:
    """A held share count across a split, in post-split shares."""
    if not math.isfinite(factor) or factor <= 0:
        raise ValueError("the split factor must be a positive number")
    return float(prior_shares) * float(factor)


def trade_across_split(target_notional: float, prior_notional: float) -> float:
    """The traded leg for a target held through a split: the difference only."""
    return abs(float(target_notional) - held_notional_across_split(prior_notional))


def large_moves(returns: pd.Series, threshold: float = LARGE_MOVE) -> pd.DataFrame:
    """Appended name-days above the threshold, largest first."""
    if len(returns) == 0:
        return pd.DataFrame(columns=["ticker", "return"])
    values = returns.dropna()
    big = values.loc[values.abs() > threshold]
    frame = big.rename("return").reset_index()
    return frame.sort_values("return", key=lambda s: s.abs(), ascending=False)


def flag_large_moves(
    returns: pd.Series,
    explained: dict[str, str] | None = None,
    threshold: float = LARGE_MOVE,
) -> list[dict[str, Any]]:
    """Every large move with its explanation, or flagged as unexplained.

    A real crash is a real return, so an unexplained move is reported rather than
    blocked: the owner reads it in the message and in `run_status`.
    """
    explained = explained or {}
    flags: list[dict[str, Any]] = []
    # positional unpacking: the second column is named `return`, which is a
    # keyword and so cannot be reached as an attribute
    for ticker, move in large_moves(returns, threshold).itertuples(
        index=False, name=None
    ):
        name = str(ticker)
        reason = explained.get(name)
        flags.append(
            {
                "ticker": name,
                "return": float(move),
                "explained_by": reason,
                "flag": "unexplained large move" if reason is None else reason,
            }
        )
    return flags


def rows(
    splits: list[Split],
    trade_date: pd.Timestamp,
    ratios: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """The appendix rows for the splits applied to one session."""
    ratios = ratios or {}
    stamp = pd.Timestamp(trade_date).date().isoformat()
    return [
        {
            "trade_date": stamp,
            "ticker": split.ticker,
            "effective_date": split.effective_date.date().isoformat(),
            "factor": float(split.factor),
            "source": split.source,
            "cross_check_ratio": ratios.get(split.ticker),
            "explained_by": "split",
            "new_ticker": None,
            "source_rate": None,
            "new_rate": None,
        }
        for split in splits
    ]


def events(trade_date: pd.Timestamp) -> pd.DataFrame:
    """The splits recorded for one session, read back from the appendix."""
    frame = store.select(TABLE)
    if frame.empty:
        return frame
    stamp = pd.Timestamp(trade_date).date().isoformat()
    return frame.loc[frame["trade_date"].astype(str) == stamp]


def describe(splits: list[Split]) -> str:
    """`split: APH 2:1 applied`, or an empty string when nothing happened."""
    if not splits:
        return ""
    parts = [f"{split.ticker} {split.ratio_label}" for split in splits]
    return "split: " + ", ".join(parts) + " applied"
