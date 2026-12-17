"""Sprint E11: the Alpaca paper execution layer.

Reuses the credit-trading-lab pattern: a `TradingClient` pointed at the
paper endpoint, notional market orders, fills captured and marked. The
credentials come from `EFB_ALPACA_PAPER_API_KEY` and
`EFB_ALPACA_PAPER_SECRET_KEY`, distinct from credit-trading-lab's names
so the two books cannot be crossed by a stale shell. Dry run is the
default: no key is read and no order leaves the process.

Account decision, resolved from Alpaca's own dashboard documentation:
the existing login supports several paper accounts ("Open New Paper
Account" in the account selector). EFB therefore uses a **separate paper
account under the existing login**, with its own API keys, so its
positions, cash, NAV and fill history are disjoint from
credit-trading-lab's without a second login.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC
from typing import Any, TypeVar, cast
from urllib.parse import urlencode

import pandas as pd

# `APIError` is what tells an evaluated-and-declined order apart from a transport
# failure, and alpaca-py is an optional dependency, so the import is guarded: a
# missing library must not break module import, only the live path that needs it.
# Bound to an `Any`-typed name so the fallback needs no ignore of its own.
API_ERROR_CLS: Any
try:  # pragma: no cover - depends on the environment
    from alpaca.common.exceptions import (
        APIError as API_ERROR_CLS,  # type: ignore[import-not-found]
    )
except ImportError:  # pragma: no cover - alpaca-py is optional
    API_ERROR_CLS = None

logger = logging.getLogger(__name__)

PAPER_ENDPOINT = "https://paper-api.alpaca.markets"
# The effective REST base is PAPER_ENDPOINT/v2; alpaca-py appends the version
# itself, so url_override carries the base without the /v2 suffix.
DRY_RUN_DEFAULT = True
DELTA_MIN_NOTIONAL = 250.0

# The market-data reads get a deadline. alpaca-py 0.44 exposes no timeout: its
# REST client calls `requests.Session.request` with no timeout at all, so a
# connection the vendor accepts and never answers blocks the evening for as long
# as the socket lives. Thirty seconds is far longer than either request takes
# when it answers (one request for the whole universe) and far shorter than the
# window in which the run is still useful.
VENDOR_TIMEOUT_SECONDS = 30.0


class VendorTimeout(TimeoutError):
    """A vendor read that did not answer inside `VENDOR_TIMEOUT_SECONDS`."""


T = TypeVar("T")


def vendor_read(
    call: Callable[[], T],
    *,
    timeout: float | None = None,
    label: str = "the vendor",
) -> T:
    """Run one vendor read with a deadline, so a hung socket cannot stall the run.

    The call runs on a thread and this waits `timeout` seconds for it, then raises
    `VendorTimeout` rather than waiting any longer. The caller treats that the same
    way it treats any other vendor error: the run goes on without the answer and the
    evening's message says which session is unverified.

    The thread is a daemon on purpose. An abandoned request cannot keep the process
    alive after the evening ends, which is the difference between a slow vendor and a
    run that never finishes. The exception the call raised, if any, is re-raised here
    so the caller sees the vendor's own error rather than a timeout it did not have.

    The deadline is read from the module constant at call time, so a test can shorten
    it without rebuilding the call it is testing.
    """
    deadline = VENDOR_TIMEOUT_SECONDS if timeout is None else timeout
    outcome: list[T] = []
    failure: list[BaseException] = []

    def target() -> None:
        try:
            outcome.append(call())
        except BaseException as exc:  # noqa: BLE001 - re-raised on this thread
            failure.append(exc)

    worker = threading.Thread(target=target, name=f"vendor-read: {label}", daemon=True)
    worker.start()
    worker.join(deadline)
    if worker.is_alive():
        raise VendorTimeout(f"{label} did not answer within {deadline:g}s")
    if failure:
        raise failure[0]
    return cast(T, outcome[0])


# Alpaca's own position intents, spelled exactly as its API takes them. Every
# order carries one, because the same side can mean open or close and the broker
# needs to be told which: a sell on a held long is a close, a sell on nothing is
# an open short, and they carry different margin, borrow and reporting treatment.
INTENT_BUY_TO_OPEN = "buy_to_open"
INTENT_BUY_TO_CLOSE = "buy_to_close"
INTENT_SELL_TO_OPEN = "sell_to_open"
INTENT_SELL_TO_CLOSE = "sell_to_close"


def position_intent(held: float, target: float) -> str:
    """The position intent for a leg from `held` to `target`, both signed dollars.

    A long increase opens long; a long decrease or a close sells to close; a new
    or larger short opens short; a short cover buys to close. A reversal never
    reaches here with both signs set, because it is split into a close tonight and
    an open the next evening, so the two sides never meet in one order.

    Returns an empty string when the leg does not move, which is not an order.
    """
    if held >= 0 and target > held:
        return INTENT_BUY_TO_OPEN
    if held > 0 and target < held:
        # A decrease and a full close are the same intent; only the size differs.
        return INTENT_SELL_TO_CLOSE
    if held <= 0 and target < held:
        return INTENT_SELL_TO_OPEN
    if held < 0 and target > held:
        return INTENT_BUY_TO_CLOSE
    return ""


# The time-in-force every order carries. `day`, not `opg`, and the reason is the
# cron's own hour.
#
# The evening cron fires at 22:30 UTC (render.yaml, `efb-live-daily`'s
# "30 15,22 * * 1-5"), which is 18:30 ET
# in summer and 17:30 ET in winter: after the 16:00 ET close and inside the
# 16:00-20:00 ET after-hours window. Alpaca's Time in Force table
# (https://docs.alpaca.markets/docs/orders-at-alpaca#time-in-force) says of `opg`:
# "OPG orders submitted after 9:28am but before 7:00pm ET will be rejected. OPG
# orders submitted after 7:00pm will be queued and routed to the following day's
# opening auction." Both spellings of the cron's slot fall inside the rejected
# window, so `opg` would be refused every evening. `cls` is the mirror image and
# is "rejected" between 3:50pm and 7:00pm ET.
#
# `day` is accepted at that hour and lands on the next session: "A day order is
# eligible for execution only on the day it is live. ... If submitted after the
# close, it is queued and submitted the following trading day." Under "Orders
# Submitted Outside of Eligible Trading Hours" the same page adds that an order
# not eligible for extended hours submitted after 4:00pm ET "will be queued up
# for release the next trading day", and a released market order fills in that
# session's opening auction, which is the next-open execution the loop wants: the
# proposal priced on Tuesday's close is executed at Wednesday's open.
#
# It is also the only TIF a notional order may carry. The Create Order schema
# says of `notional`: "dollar amount to trade. Cannot work with `qty`. Can only
# work for market order types and day for time in force."
#
# The smoke test that proves this against the real paper account is
# `scripts/smoke_order_timing.py`, and it refuses to run outside the cron's own
# window because the hour is the point.
NEXT_OPEN_TIF = "day"


@dataclass(frozen=True)
class Fill:
    """One submitted order and what came back.

    `reason_code` is set on every leg that never became a submitted order, and it
    is the durable record of that intent: Alpaca does not persist a submit-time
    rejection as an order record, so the code and its detail are the only evidence
    the leg was ever intended. See the reason-code block below.
    """

    ticker: str
    order_id: str
    intended_notional: float
    filled_notional: float
    fill_price: float
    status: str
    reason_code: str = ""
    detail: str = ""
    # The Alpaca position intent the leg carried, so the log says open vs close.
    intent: str = ""
    # The id the leg was sent with, so the row can be tied to the broker's own
    # order without a second lookup, and a rerun's rejection can be traced to the
    # id it collided with.
    client_order_id: str = ""
    # True when the broker already held an order under this leg's id and the run
    # resolved that order instead of submitting a second copy.
    resolved: bool = False
    # The symbol the order actually carried when the broker's feed spells the
    # company differently from the loop's own ticker (a rename). Empty is the
    # ordinary case, where the two agree, and it is what the caller reads to name
    # the rename in the email rather than leaving the two names unexplained.
    broker_symbol: str = ""
    # What the order saw when it went out: the bid, the ask, their mid and the
    # instant the quote was read. Empty when the quote could not be read, which is
    # recorded as absent rather than as zero - a missing quote is not a tight one.
    submitted_bid: float | None = None
    submitted_ask: float | None = None
    submitted_mid: float | None = None
    quoted_at: str = ""


# ---------------------------------------------------------------- rate limiting
#
# Alpaca's trading API allows 200 requests per minute. This loop reads an asset
# per short open and then submits, so the submissions are spaced rather than the
# requests counted: a shared token bucket would need every caller to share a
# clock, and the interval is one number that is easy to read and to test. 0.35 s
# between submissions is about 171 a minute, which leaves room for the reads.
RATE_LIMIT_PER_MINUTE = 200
MIN_SUBMIT_INTERVAL_SECS = float(os.environ.get("EFB_MIN_SUBMIT_INTERVAL_SECS", "0.35"))


def client_order_id(close: Any, ticker: str, side: str, *, prefix: str = "efb") -> str:
    """A deterministic id for one leg, from the three things that define it.

    Alpaca requires `client_order_id` to be unique per account and refuses a
    repeat, so a rerun of the same evening cannot double-submit: the second
    attempt is rejected by the broker rather than sent. The id is recomputed from
    the proposal rather than stored, so it survives a wiped container and does not
    depend on the loop remembering anything.

    `prefix` keeps a different tool's ids from ever colliding with the book's: a
    smoke order sent under `efb-smoke` can never be mistaken for, or block, a real
    leg, even on the same close and ticker.
    """
    stamp = pd.Timestamp(close).date().isoformat() if close else "unknown"
    digest = hashlib.sha256(f"{stamp}|{ticker}|{side}".encode()).hexdigest()[:12]
    return f"{prefix}-{stamp}-{ticker}-{str(side)[:1].upper()}-{digest}"[:128]


class Throttle:
    """A minimum interval between submissions.

    `clock` and `sleep` are injectable so a test can prove the waiting happened
    without waiting for it, which is the only way to test a sleep.
    """

    def __init__(
        self,
        interval: float = MIN_SUBMIT_INTERVAL_SECS,
        clock: Any = time.monotonic,
        sleep: Any = time.sleep,
    ) -> None:
        self.interval = float(interval)
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> float:
        """Sleep if the last submission was recent, and return the slept time."""
        if self.interval <= 0:
            return 0.0
        now = self._clock()
        slept = 0.0
        if self._last is not None:
            remaining = self.interval - (now - self._last)
            if remaining > 0:
                self._sleep(remaining)
                slept = remaining
                now += remaining
        self._last = now
        return slept


# ---------------------------------------------------------------- reason codes
#
# Every leg that does not become a submitted order carries one of these. They are
# the audit trail, not decoration: Alpaca does not persist a submit-time rejection
# as an order record at all (credit-trading-lab v9.2 established this on
# 2026-09-24, after a rejected sell_to_open left no trace in the order history over
# a 30 day window), so the code and its detail are the only durable evidence that
# the leg was ever intended.
#
# The vocabulary and the policy are v9.2's. Order-level failures continue and log,
# because the broker evaluated the order and declined it: the state is known, and
# the rest of the book should still trade. A transport-class failure halts
# submission, because Alpaca may or may not have received the order and continuing
# would stack ambiguity on ambiguity.
REASON_ALPACA_ERROR = "ALPACA_API_ERROR"
REASON_SUBMIT_UNKNOWN = "SUBMIT_EXCEPTION_UNKNOWN_STATE"
REASON_SKIPPED_AFTER_HALT = "SKIPPED_AFTER_HALT"
REASON_QTY_ROUNDS_TO_ZERO = "QTY_ROUNDS_TO_ZERO"
# A short cover whose notional is worth less than one whole share. The run sized
# the cover, the floor to whole shares left nothing to send, and the short stays
# that much bigger than its target until the next evening. It is recorded like the
# minimum-notional skip - a leg with its reason, and not a failure of the run -
# because the alternative is a fractional cover whose rounding is the broker's.
REASON_COVER_UNDER_ONE_SHARE = "COVER_UNDER_ONE_SHARE"
# A leg whose change is smaller than an order is worth. The run chose not to send
# it, which is not a failure: it is recorded with this code and named in the
# email, and it does not make the run incomplete.
REASON_BELOW_MIN_NOTIONAL = "BELOW_MIN_NOTIONAL"
REASON_SHORT_CHECK_FAILED = "SHORTABLE_CHECK_FAILED"
REASON_NOT_TRADABLE = "ASSET_NOT_TRADABLE"
# The asset itself is retired: acquired, delisted or otherwise not active. Distinct
# from NOT_TRADABLE, which is a live asset the broker will not let this account trade,
# because the two have different answers - one waits for a corporate action to be
# applied, the other for the broker to change its mind.
REASON_ASSET_INACTIVE = "ASSET_INACTIVE"
REASON_NOT_SHORTABLE = "ASSET_NOT_SHORTABLE"
REASON_NOT_EASY_TO_BORROW = "ASSET_NOT_EASY_TO_BORROW"
# A ticker the broker's asset feed does not carry under any symbol, so there is
# nothing to send an order for. Sending it anyway is an order the broker rejects
# every evening, which is a nightly red herring rather than a trade: the leg is
# recorded with this code and named in the email instead.
REASON_SYMBOL_NOT_FOUND = "SYMBOL_NOT_FOUND"
# A close whose size cannot be computed: no price and no broker quantity to take
# the whole position from. Guessing is worse than not sending.
REASON_CLOSE_QTY_UNKNOWN = "CLOSE_QUANTITY_UNKNOWN"

# The status a leg carries when it was never submitted. The code beside it says
# why, and the two are kept separate so a reader can group by either.
SKIPPED = "SKIPPED"


# What the broker says when the security itself cannot be traded. Its words, not a
# guess: on 2026-11-04 the answer to a KVUE close was `{"code":40010001,"message":
# "asset KVUE is not active"}`, and the same code comes back for a name the account
# may not trade. These are definitive - a retry is told the same thing - so the leg
# is a refusal and the close files, rather than an uncertainty that keeps the day
# open and the job reporting an error.
PERMANENT_REFUSAL_PHRASES = (
    "is not active",
    "not tradable",
    "is not tradable",
    "asset is not active",
    "cannot be traded",
    "not allowed to trade",
)


def definitive_asset_refusal(exc: Exception) -> str | None:
    """The asset code when the broker's own message says the security is unusable."""
    text = str(exc).lower()
    if not any(phrase in text for phrase in PERMANENT_REFUSAL_PHRASES):
        return None
    if "not tradable" in text or "cannot be traded" in text or "not allowed" in text:
        return REASON_NOT_TRADABLE
    return REASON_ASSET_INACTIVE


def classify_submit_failure(exc: Exception) -> tuple[str, bool]:
    """(reason_code, halts_run) for a submit that raised.

    An `APIError` means the broker evaluated the order and declined it, so the
    state is known, the leg is recorded and the book keeps trading. A 4xx that says
    the asset itself cannot be traded is stronger than "the broker declined": it
    can never be accepted, so it is recorded with the asset code, which is in
    `UNREACHABLE_REFUSALS` and in the refusal set the day is filed by. Anything
    else is transport-class: the order may have arrived, so submission halts and
    the remaining legs are recorded as not attempted.
    """
    # The broker's own words are checked before the exception's class, because a
    # refusal stays a refusal however it arrives: a wrapped or re-raised error whose
    # message says the asset is not active cannot become "not confirmed" on the way
    # up, which is the state that left 2026-11-04's close unfiled.
    asset_code = definitive_asset_refusal(exc)
    if asset_code is not None:
        return asset_code, False
    if API_ERROR_CLS is not None and isinstance(exc, API_ERROR_CLS):
        return REASON_ALPACA_ERROR, False
    return REASON_SUBMIT_UNKNOWN, True


def asset_flags(
    client, symbol: str, cache: dict[str, dict[str, bool]] | None = None
) -> dict[str, bool]:
    """The broker's own flags for one symbol, read live once per run.

    Shortability is not static: the same name filled sell_to_open on three
    September days and reported `shortable=false` on the fourth (v9.2,
    2026-09-24), so a cached or hardcoded list would have been wrong. The cache
    here is per run and never persisted across runs.
    """
    held = {} if cache is None else cache
    key = str(symbol)
    if key not in held:
        asset = client.get_asset(key)
        held[key] = {
            "tradable": bool(getattr(asset, "tradable", False)),
            "shortable": bool(getattr(asset, "shortable", False)),
            "easy_to_borrow": bool(getattr(asset, "easy_to_borrow", False)),
        }
    return held[key]


_MERGER_CACHE: dict[str, str] = {}
_MERGER_READ: dict[str, bool] = {}


def merger_reason(
    symbol: str,
    *,
    client: Any = None,
    window_days: int = 45,
    cache: dict[str, str] | None = None,
) -> str:
    """What the broker's corporate-actions feed says happened to a retired asset.

    One request per run, shared by every leg, and only ever made when a ticker was
    missing from the active feed. The record the broker keeps for the Kenvue
    acquisition is `merger_completion`, initiating symbol KMB, target symbol KVUE,
    with no dates of its own, so the reason names the parties and says the completion
    is what retired the asset; a record that carries an ex-date or a declaration date
    is quoted with it. Anything that fails here returns "" and the leg is refused on
    the asset status alone, which is still a refusal.
    """
    held = _MERGER_CACHE if cache is None else cache
    key = str(symbol).upper().strip()
    if key in held:
        return held[key]
    if cache is None and _MERGER_READ.get("done"):
        return held.get(key, "")
    if client is None:
        return ""
    try:
        from datetime import datetime, timedelta

        from alpaca.trading.requests import (  # type: ignore
            GetCorporateAnnouncementsRequest,
        )

        until = datetime.now(UTC).date()
        since = until - timedelta(days=int(window_days))
        # The request's own enums, so the types agree with the SDK rather than with a
        # string that happens to validate today.
        from alpaca.trading.enums import CorporateActionType  # type: ignore

        records = client.get_corporate_announcements(
            GetCorporateAnnouncementsRequest(
                ca_types=[CorporateActionType.MERGER, CorporateActionType.SPINOFF],
                since=since,
                until=until,
            )
        )
        found: dict[str, str] = {}
        for record in records or []:
            target = str(getattr(record, "target_symbol", "") or "").upper()
            initiating = str(getattr(record, "initiating_symbol", "") or "").upper()
            if not target:
                continue
            raw_sub_type = getattr(record, "ca_sub_type", "") or ""
            subtype = str(getattr(raw_sub_type, "value", raw_sub_type)).lower()
            when = (
                getattr(record, "ex_date", None)
                or getattr(record, "declaration_date", None)
                or getattr(record, "payable_date", None)
            )
            parts = [str(subtype).replace("_", " ") or "corporate action"]
            if initiating:
                parts.append(f"{initiating} and {target}")
            if when:
                parts.append(f"dated {when}")
            found[target] = ", ".join(parts)
        held.update(found)
        held.setdefault(key, "")
    except Exception as exc:  # noqa: BLE001 - the status alone still refuses the leg
        logger.warning(
            "the broker's corporate-actions feed could not be read (%s), so a "
            "retired ticker is refused on its status alone",
            type(exc).__name__,
        )
        held.setdefault(key, "")
    if cache is None:
        _MERGER_READ["done"] = True
    return held.get(key, "")


def merger_announcements(
    *,
    client: Any = None,
    window_days: int = 90,
    cache: dict[str, Any] | None = None,
) -> list[Any]:
    """The broker's merger announcements for the window, read once per cache.

    The raw records, for the callers that need the terms and the dates rather than
    the one sentence the mail carries: `live.pending_deals` reads this to decide
    which names are pending targets and which rows a completion needs. One request
    for the window whatever the symbol count, and a failed read is an empty list with
    a note - a warning about a deal must never stop an evening, the same rule
    `pending_acquisitions` already follows.
    """
    if client is None:
        return []
    held = {} if cache is None else cache
    if "rows" not in held:
        try:
            from datetime import datetime, timedelta

            from alpaca.trading.enums import CorporateActionType  # type: ignore
            from alpaca.trading.requests import (  # type: ignore
                GetCorporateAnnouncementsRequest,
            )

            until = datetime.now(UTC).date()
            since = until - timedelta(days=int(window_days))
            records = client.get_corporate_announcements(
                GetCorporateAnnouncementsRequest(
                    ca_types=[CorporateActionType.MERGER],
                    since=since,
                    until=until,
                )
            )
            held["rows"] = list(records or [])
        except Exception as exc:  # noqa: BLE001 - a note, never a step
            logger.warning(
                "the broker's merger announcements could not be read (%s), so "
                "nothing is known about pending deals tonight",
                type(exc).__name__,
            )
            held["rows"] = []
    return list(held["rows"])


def pending_acquisitions(
    symbols: Iterable[str],
    *,
    client: Any = None,
    window_days: int = 90,
    cache: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Announced mergers the loop holds the target or the acquirer of, read-only.

    One request for the window, shared by every held name, and it never touches an
    order: the answer is a sentence in the owner's mail, not a trading decision. The
    request's own window is 90 days, which is the vendor's limit.

    A record is **pending** when its subtype is not `merger_completion`. The three
    states the feed carries are a completion, an update to an announced deal, and a
    bare merger record; only the completion has happened. Terms are quoted when the
    record carries them - `new_rate` acquirer shares and `cash` a target share - and
    said to be unpublished when it does not, which is the KVUE case: its completion
    record carried `cash=0.0` and `new_rate=0.0` while the filing said 0.14625 plus
    $3.50, so the filing, not the feed, is where terms come from.
    """
    wanted = {str(symbol).upper().strip() for symbol in symbols if str(symbol).strip()}
    if not wanted or client is None:
        return []
    records = merger_announcements(
        client=client, window_days=window_days, cache=cache
    )
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for record in records:
        target = str(getattr(record, "target_symbol", "") or "").upper()
        acquirer = str(getattr(record, "initiating_symbol", "") or "").upper()
        if target not in wanted and acquirer not in wanted:
            continue
        raw_sub = getattr(record, "ca_sub_type", "") or ""
        subtype = str(getattr(raw_sub, "value", raw_sub))
        if subtype == "merger_completion":
            continue
        key = (target, acquirer)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "target": target,
                "acquirer": acquirer,
                "subtype": subtype,
                "terms": _merger_terms(record),
            }
        )
    return sorted(out, key=lambda row: (row["target"], row["acquirer"]))


def _merger_terms(record: Any) -> str:
    """The terms the record carries, or "" when it carries none."""
    try:
        cash = float(getattr(record, "cash", 0.0) or 0.0)
        rate = float(getattr(record, "new_rate", 0.0) or 0.0)
    except (TypeError, ValueError):  # pragma: no cover - a malformed record
        return ""
    parts: list[str] = []
    if rate > 0:
        parts.append(f"{rate:g} acquirer share{'' if rate == 1 else 's'} a share")
    if cash > 0:
        parts.append(f"${cash:,.2f} a share in cash")
    return " plus ".join(parts)


def short_refusal(
    client, ticker: str, cache: dict[str, dict[str, bool]] | None = None
) -> tuple[str, str] | None:
    """Why a short leg may not be submitted, or None when it may.

    Both flags are checked, in the order tradable, shortable, easy_to_borrow, so
    the reason code names the first thing that was actually wrong rather than a
    convenient one. A check that itself fails is a refusal too, and says why: a
    short that could not be verified is not a short that may be sent.
    """
    try:
        flags = asset_flags(client, ticker, cache)
    except Exception as exc:  # noqa: BLE001 - a failed check is a refusal
        return REASON_SHORT_CHECK_FAILED, f"{type(exc).__name__}: {exc}"
    if not flags["tradable"]:
        return REASON_NOT_TRADABLE, f"{ticker} reports tradable=false"
    if not flags["shortable"]:
        return REASON_NOT_SHORTABLE, f"{ticker} reports shortable=false"
    if not flags["easy_to_borrow"]:
        return REASON_NOT_EASY_TO_BORROW, f"{ticker} reports easy_to_borrow=false"
    return None


def _skipped(
    ticker: str, notional: float, code: str, detail: str, intent: str = ""
) -> Fill:
    """A leg that was never submitted, with the code that says why."""
    return Fill(
        ticker=ticker,
        order_id="",
        intended_notional=notional,
        filled_notional=0.0,
        fill_price=0.0,
        status=SKIPPED,
        reason_code=code,
        detail=detail,
        intent=intent,
    )


class BrokerAsset:
    """One asset as the checks need it, from a dict row or an SDK object.

    The feed is read as raw dicts because the SDK's model validates `exchange`
    against a fixed list, and the broker added one the model does not know (`TXSE`,
    ten rows on 2026-11-04): the whole list failed to parse, the resolver fell back
    to "keep the run's own spelling" for every ticker, and the asset-status check
    was silently off for the night. A row that parses into this carries only what
    the checks use, so a new enum value cannot disable them.
    """

    __slots__ = ("symbol", "id", "status", "tradable", "shortable", "easy_to_borrow")

    def __init__(
        self,
        symbol: str,
        id: str = "",
        status: str = "",
        tradable: bool = False,
        shortable: bool = False,
        easy_to_borrow: bool = False,
    ) -> None:
        self.symbol = symbol
        self.id = id
        self.status = status
        self.tradable = tradable
        self.shortable = shortable
        self.easy_to_borrow = easy_to_borrow

    def __repr__(self) -> str:  # pragma: no cover - a diagnostic
        return (
            f"BrokerAsset(symbol={self.symbol!r}, status={self.status!r}, "
            f"tradable={self.tradable!r})"
        )

    @classmethod
    def from_row(cls, row: Any) -> BrokerAsset:
        def _flag(name: str) -> bool:
            value = (
                row.get(name) if isinstance(row, Mapping) else getattr(row, name, False)
            )
            return bool(value)

        def _text(name: str) -> str:
            value = (
                row.get(name) if isinstance(row, Mapping) else getattr(row, name, "")
            )
            text = getattr(value, "value", value)
            return str(text or "")

        return cls(
            symbol=_text("symbol"),
            id=_text("id"),
            status=_text("status"),
            tradable=_flag("tradable"),
            shortable=_flag("shortable"),
            easy_to_borrow=_flag("easy_to_borrow"),
        )


@dataclass(frozen=True)
class SymbolResolution:
    """Which symbol the broker carries a ticker under, and how that was found."""

    ticker: str
    # The symbol to submit. Empty when the feed carries no asset for this ticker
    # at all, which is the one state the run must not send an order in.
    symbol: str
    asset_id: str
    renamed: bool
    missing: bool
    detail: str
    # The broker carries the asset and reports it inactive, so no leg can ever be
    # sent for it. `missing` is set too, because there is no symbol to submit under;
    # this is what tells the caller *why*, which decides whether the leg is carried
    # (a rename, a temporary refusal) or recorded as owed and never resent.
    inactive: bool = False


class SymbolResolver:
    """The broker's current symbol for a ticker, by the asset's own identity.

    A rename is not a delisting. On 2026-10-05 the vendor still said PSKY while
    the broker's feed carried the same security - asset id `5b47111b…`, CUSIP
    69932A204 - as SKYD, and the order sent under the stale spelling was rejected
    at the next open. The order's own fields do not state that: `symbol` says
    PSKY, `status` says rejected, and the asset that owns the `asset_id` is the
    only thing that connects the two names. The identity is therefore the asset
    id, and this resolves a ticker to the symbol the broker *currently* carries it
    under, so the run trades the company it sized rather than the spelling it was
    handed.

    Two reads, both once per run and both lazy. The whole active US-equity feed
    answers the ordinary case in one request. A ticker the feed no longer lists is
    resolved through the account's own order history, which is the only place the
    old spelling and the asset id appear together, and then through the feed's
    asset-id index for the current spelling.

    A feed that cannot be read is *not* an answer. It leaves every ticker
    unresolved, and reading that as "no such asset" would stop the whole book over
    a transport failure, so this falls back to the loop's own spelling - exactly
    how the run behaved before this class existed. The history lookup failing is
    the opposite case and is answered as unresolved, because a ticker the feed
    does not carry, whose identity cannot be established either, is a leg whose
    order the broker will refuse.
    """

    def __init__(
        self,
        client: Any,
        *,
        cache: dict[str, SymbolResolution] | None = None,
        assets: Any = None,
        order_reader: Callable[[str], list[Any]] | None = None,
    ) -> None:
        self._client = client
        self._cache: dict[str, SymbolResolution] = {} if cache is None else cache
        self._assets = assets
        self._order_reader = order_reader
        self._by_symbol: dict[str, Any] | None = None
        self._by_id: dict[str, Any] = {}
        self._feed_failed = False
        # The retired half of the feed, read at most once and only when a ticker is
        # not in the active one. An acquired name is kept there by the broker, which
        # is how a leg can say "acquired" rather than "no such ticker".
        self._inactive_by_symbol: dict[str, Any] | None = None
        self._inactive_failed = False
        # How the status check was made, for the record and the message. A check
        # that had to degrade must be visible: `reason` is the class and message of
        # whatever stopped the batched read, and `checked_one_by_one` counts the
        # names verified with a single-symbol read instead.
        self._feed_reason = ""
        self._checked_one_by_one = 0

    def _load(self) -> None:
        """The feed, once per run, or the mark that it could not be read."""
        if self._by_symbol is not None or self._feed_failed:
            return
        if self._assets is None:
            if self._client is None:
                self._feed_failed = True
                return
            self._assets = self._read_feed("active")
            if self._assets is None:
                self._feed_failed = True
                return
        self._by_symbol = {
            asset.symbol: asset for asset in self._assets if asset.symbol
        }
        self._by_id = {asset.id: asset for asset in self._assets if asset.id}

    def _read_feed(self, status: str) -> list[BrokerAsset] | None:
        """One status's US equities, as plain rows, or None when it cannot be read.

        The raw endpoint first: its rows are dicts, so a value the SDK's model does
        not know cannot fail the whole list. The SDK path is the fallback, and the
        reason it failed is kept for the message rather than swallowed.
        """
        if self._client is None:
            self._feed_reason = "no broker client"
            return None
        try:
            rows = self._client.get(
                "/assets",
                data={"status": status, "asset_class": "us_equity"},
            )
            assets = [BrokerAsset.from_row(row) for row in rows or []]
            if assets:
                return assets
            self._feed_reason = "the feed answered no rows"
        except Exception as exc:  # noqa: BLE001 - the SDK path gets its own try
            # Deliberately not silent: a degraded check says so in the message.
            if not self._feed_reason:
                self._feed_reason = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "the raw asset feed could not be read (%s), trying the SDK",
                type(exc).__name__,
            )
        try:
            from alpaca.trading.enums import AssetClass, AssetStatus  # type: ignore
            from alpaca.trading.requests import GetAssetsRequest  # type: ignore

            wanted = AssetStatus.ACTIVE if status == "active" else AssetStatus.INACTIVE
            rows = self._client.get_all_assets(
                GetAssetsRequest(status=wanted, asset_class=AssetClass.US_EQUITY)
            )
            return [BrokerAsset.from_row(row) for row in rows or []]
        except Exception as exc:  # noqa: BLE001 - reported through the reason
            self._feed_reason = self._feed_reason or f"{type(exc).__name__}: {exc}"
            logger.warning(
                "the broker's asset feed could not be read (%s), so each name "
                "submitted tonight is checked with a single-symbol read",
                type(exc).__name__,
            )
            return None

    def asset_check_summary(self) -> dict[str, Any]:
        """How tonight's asset-status check was made, for the manifest and the mail."""
        degraded = self._feed_failed or bool(self._checked_one_by_one)
        return {
            "feed": "unreadable" if self._feed_failed else "ok",
            "reason": self._feed_reason if degraded else "",
            "checked_one_by_one": int(self._checked_one_by_one),
        }

    def _load_inactive(self) -> None:
        """The inactive half of the asset feed, once per run and only if needed.

        The active feed is the batched read every run already makes; this is the
        second, and it is asked for only when a ticker was not in the first. A
        failure leaves the index empty rather than stopping anything: the leg is
        then answered by the history lookup exactly as it was before this existed.
        """
        if self._inactive_by_symbol is not None or self._inactive_failed:
            return
        if self._client is None:
            self._inactive_failed = True
            return
        assets = self._read_feed("inactive")
        if assets is None:
            logger.warning(
                "the broker's inactive asset feed could not be read, so a retired "
                "ticker is answered by a single-symbol read instead",
            )
            self._inactive_failed = True
            return
        self._inactive_by_symbol = {
            asset.symbol: asset for asset in assets if asset.symbol
        }

    def _history_asset_id(self, ticker: str) -> str:
        """The asset id the account's own last order under this symbol carried.

        The only read that can connect a spelling the feed has dropped to the
        asset that still exists, because the corporate-actions feed is keyed by
        CUSIP and the asset object carries none.
        """
        try:
            if self._order_reader is not None:
                orders = self._order_reader(ticker)
            elif self._client is not None:
                from alpaca.trading.enums import QueryOrderStatus  # type: ignore
                from alpaca.trading.requests import GetOrdersRequest  # type: ignore

                # The endpoint's own default order is most recent first, which is
                # the order this wants: the last order under the spelling is the
                # one carrying the asset id the ticker still belongs to.
                orders = self._client.get_orders(
                    GetOrdersRequest(
                        symbols=[ticker],
                        status=QueryOrderStatus.ALL,
                        limit=25,
                    )
                )
            else:
                return ""
        except Exception as exc:  # noqa: BLE001 - reported as unresolved below
            logger.warning(
                "could not read the order history for %s (%s)",
                ticker,
                type(exc).__name__,
            )
            return ""
        for order in orders or []:
            value = str(getattr(order, "asset_id", "") or "")
            if value:
                return value
        return ""

    def resolve(self, ticker: str) -> SymbolResolution:
        """The broker's symbol for one ticker, cached for the run."""
        key = str(ticker).upper().strip()
        if key in self._cache:
            return self._cache[key]
        self._load()
        if self._by_symbol is None:
            # The feed could not be read. Asking the broker about this one name is
            # the fallback, and it is counted and reported: assuming the name is
            # live because a batch read failed is how KVUE reached the broker on
            # 2026-11-04 and came back "asset KVUE is not active".
            result = self._check_one(key)
        elif key in self._by_symbol:
            asset = self._by_symbol[key]
            result = SymbolResolution(
                key, key, str(getattr(asset, "id", "") or ""), False, False, ""
            )
        else:
            result = self._resolve_stale(key)
        self._cache[key] = result
        return result

    def _check_one(self, ticker: str) -> SymbolResolution:
        """One name's asset, read on its own, when the list could not be read.

        A retired asset is reported as such; a live one keeps the run's spelling; a
        read that fails is `SHORT_CHECK_FAILED`-class uncertainty and the leg is
        refused rather than sent on an assumption. Every call is counted so the
        message can say how many names were checked this way.
        """
        self._checked_one_by_one += 1
        if self._client is None:
            return SymbolResolution(
                ticker, ticker, "", False, False, "no broker client to check the asset"
            )
        try:
            asset = BrokerAsset.from_row(self._client.get_asset(ticker))
        except Exception as exc:  # noqa: BLE001 - a failed check is not a licence
            logger.warning(
                "the asset for %s could not be checked (%s), so its leg is refused",
                ticker,
                type(exc).__name__,
            )
            return SymbolResolution(
                ticker,
                "",
                "",
                False,
                True,
                f"{ticker}: the broker's asset record could not be read "
                f"({type(exc).__name__}), so no leg can be sent for it",
                True,
            )
        if asset.status and asset.status.lower() != "active":
            return SymbolResolution(
                ticker,
                "",
                asset.id,
                False,
                True,
                self._retired_detail(ticker, asset),
                True,
            )
        return SymbolResolution(
            ticker, asset.symbol or ticker, asset.id, False, False, ""
        )

    def _resolve_stale(self, ticker: str) -> SymbolResolution:
        """A ticker the active feed does not carry: renamed, retired, or gone."""
        asset_id = self._history_asset_id(ticker)
        asset = self._by_id.get(asset_id) if asset_id else None
        symbol = str(getattr(asset, "symbol", "") or "") if asset is not None else ""
        if not symbol:
            retired = self._retired_asset(ticker, known=bool(asset_id))
            if retired is not None:
                return SymbolResolution(
                    ticker,
                    "",
                    str(getattr(retired, "id", "") or asset_id),
                    False,
                    True,
                    self._retired_detail(ticker, retired),
                    True,
                )
            return SymbolResolution(
                ticker,
                "",
                asset_id,
                False,
                True,
                f"{ticker}: the broker's asset feed carries no asset for this "
                "ticker, under this symbol or any other",
            )
        return SymbolResolution(
            ticker,
            symbol,
            asset_id,
            symbol != ticker,
            False,
            f"{ticker} now trades as {symbol}",
        )

    def _retired_asset(self, ticker: str, known: bool = False) -> Any | None:
        """The broker's own record of a ticker it carries but no longer trades.

        The inactive list answers in one request; when it could not be read, or does
        not carry the ticker (as on 2026-11-04, when KVUE was in neither list), the
        name is read on its own, because a status is the one thing a leg cannot be
        sent without.

        `known` says the account's own last order under this spelling carries an
        asset id, which is what makes the single read worth its request: a ticker the
        book has never bought is simply not listed, and reading it one by one would
        be a read of a symbol the broker does not have.
        """
        self._load_inactive()
        asset = (
            None
            if self._inactive_by_symbol is None
            else self._inactive_by_symbol.get(ticker)
        )
        if asset is not None:
            return asset
        if self._client is None or not (known or self._inactive_by_symbol is None):
            return None
        self._checked_one_by_one += 1
        try:
            single = BrokerAsset.from_row(self._client.get_asset(ticker))
        except Exception as exc:  # noqa: BLE001 - unresolved, as before
            logger.warning(
                "the asset for %s could not be read (%s), so it stays unresolved",
                ticker,
                type(exc).__name__,
            )
            return None
        if single.status and single.status.lower() != "active":
            return single
        return None

    def _retired_detail(self, ticker: str, asset: Any) -> str:
        """Why a leg cannot be sent, in the broker's own terms.

        The asset says only that it is inactive; the corporate-actions feed is what
        says what happened, so one request for the recent merger and spin-off
        announcements turns "inactive" into "acquired on 2026-11-02", which is the
        difference between a leg to owe and a bug to chase. A read that fails leaves
        the status alone rather than inventing a reason.
        """
        status = str(getattr(asset, "status", "") or "inactive")
        reason = merger_reason(ticker, client=self._client)
        tail = f": {reason}" if reason else ""
        return (
            f"{ticker}: the broker reports the asset {status}, so no leg can be "
            f"sent for it{tail}"
        )

    def renames(self, tickers: Any) -> dict[str, str]:
        """{ticker: broker symbol} for the tickers the broker spells differently.

        What the positions check needs: the broker's book is keyed by symbol and
        the store's by ticker, so without this a rename reads as one name the loop
        holds and the account does not have plus one name the account has and the
        loop does not hold, which is one company counted twice.
        """
        out: dict[str, str] = {}
        for ticker in tickers:
            resolution = self.resolve(str(ticker))
            if resolution.renamed and resolution.symbol:
                out[resolution.ticker] = resolution.symbol
        return out


def shortable_map(resolver: Any, tickers: Any = None) -> dict[str, bool]:
    """The broker's own `shortable` flag for each ticker the feed carries.

    Item 18: the sizing shorts about half the book, and a name the broker will not
    lend is in the book until the moment its leg is built, when it comes back
    `ASSET_NOT_SHORTABLE` and the account ends the day short of its own target. This
    is the read that lets the book be one the loop can hold.

    Two properties matter. It is the *feed's* answer rather than a per-symbol call,
    because `SymbolResolver` reads the whole active US-equity feed once and 499
    single-symbol reads before sizing would be 499 requests. And a ticker the feed
    does not carry is **absent** from the mapping rather than `False`: an unresolved
    name is not a name the broker refused, and the caller must not drop it on the
    strength of a read that did not answer.
    """
    loader = getattr(resolver, "_load", None)
    if loader is not None:
        loader()
    by_symbol = getattr(resolver, "_by_symbol", None)
    if not isinstance(by_symbol, dict):
        return {}
    symbols = list(by_symbol) if tickers is None else [str(t) for t in tickers]
    out: dict[str, bool] = {}
    for ticker in symbols:
        asset = by_symbol.get(str(ticker))
        if asset is None:
            continue
        out[str(ticker)] = bool(getattr(asset, "shortable", False))
    return out


def connect(dry_run: bool = DRY_RUN_DEFAULT):
    """The Alpaca paper client, or None in dry run.

    The live path reads paper keys from the environment, never from a
    file and never from the repo. `alpaca-py` is an optional dependency;
    a clear error names it when it is missing.
    """
    if dry_run:
        return None
    key = os.environ.get("EFB_ALPACA_PAPER_API_KEY")
    secret = os.environ.get("EFB_ALPACA_PAPER_SECRET_KEY")
    if not key or not secret:
        raise RuntimeError(
            "Alpaca paper keys are required outside dry run and are read "
            "from EFB_ALPACA_PAPER_API_KEY and EFB_ALPACA_PAPER_SECRET_KEY only"
        )
    try:
        from alpaca.trading.client import TradingClient
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise RuntimeError(
            "the live Alpaca path needs alpaca-py; install it or run dry"
        ) from exc
    return TradingClient(
        api_key=key,
        secret_key=secret,
        paper=True,
        url_override=PAPER_ENDPOINT,
    )


def read_only_client() -> object:
    """The paper client for a rehearsal's read-only broker checks.

    Fails closed: `connect(dry_run=False)` refuses when the keys are absent, so a
    rehearsal never runs blind. It is read-only by construction in the caller: it
    is used only to resolve each leg's asset, and the order path stays in dry run,
    so nothing can be submitted through it.
    """
    return connect(dry_run=False)


def get_buying_power(client) -> float:
    """The account's available buying power, or a raised failure.

    No fallback, for the same reason `get_nav` has none: a read that silently
    restored a design default would report healthy while blind.
    """
    value = float(client.get_account().buying_power)
    if not math.isfinite(value) or value < 0:
        raise RuntimeError(f"invalid buying power: {value}")
    return value


def check_buying_power(client, orders) -> float:
    """Raise unless the run's traded notional fits inside available buying power.

    Alpaca applies a buying-power check to longs and to short sells alike and
    reduces available buying power by every open order, so a book that does not
    fit is rejected leg by leg and the run ends half-built. The check is on the
    whole run before any submission, and the bound is the traded notional, the
    same number the brake uses. A failure raises and no order is sent.
    """
    buying_power = get_buying_power(client)
    required = float(sum(abs(order.traded_notional) for order in orders))
    if required > buying_power:
        raise RuntimeError(
            f"the run needs {required:,.0f} of traded notional and the account "
            f"has {buying_power:,.0f} of buying power, so no order was sent"
        )
    return buying_power


def read_client():
    """A paper client for reading the account, or None without keys.

    Reading is free and read-only, so the evening reads the account even in dry
    run: `connect(dry_run=True)` returns None because it guards *submission*, and
    the question "what does the broker hold" has a real answer before the flip.
    No keys is not an error here; it is a question that could not be asked, and
    the caller says so rather than pretending the account is empty.
    """
    key = os.environ.get("EFB_ALPACA_PAPER_API_KEY", "").strip()
    secret = os.environ.get("EFB_ALPACA_PAPER_SECRET_KEY", "").strip()
    if not key or not secret:
        return None
    return connect(dry_run=False)


def get_nav(client) -> float:
    """The live account equity, or a raised failure.

    There is no fallback. Both guards are fractions of NAV, so a read that
    silently restored the design default would report healthy while blind,
    which is worse than no guard. A failed or invalid read raises and the
    run fails with no orders.
    """
    equity = float(client.get_account().equity)
    if not math.isfinite(equity) or equity <= 0:
        raise RuntimeError(f"invalid live account equity: {equity}")
    return equity


class AccountMismatch(RuntimeError):
    """The keys reach an account other than the one the owner named."""


# The account the keys are supposed to reach, as the owner reads it off Alpaca's
# dashboard: the `account_number` (the PA... value), not the internal `id`, which
# no dashboard shows and nobody can check by eye.
ACCOUNT_ID_ENV = "EFB_ALPACA_ACCOUNT_ID"


def account_number(account: Any) -> str:
    """The account's public number, the PA... value Alpaca shows.

    Alpaca calls this `account_number` and it is the identifier a human can read
    back from the dashboard. The internal `id` is a UUID, so a guard written on it
    could not be checked by the owner even though it would pass.
    """
    return str(getattr(account, "account_number", "") or "").strip()


def check_account_identity(number: str, expected: str | None) -> str:
    """Refuse unless the keys reach the account the owner named, and say so.

    The EFB keys are separate from the credit lab's, and both are paper accounts
    under one Alpaca login: a key pasted from the wrong project trades the wrong
    book, and every number after that is about somebody else's account. So the
    account is named in `EFB_ALPACA_ACCOUNT_ID` and every run compares the number
    the broker reports against it.

    Unset refuses rather than passes. There is nothing to compare against, and a
    guard that answers "I could not tell" by continuing is the guard this exists
    to replace; the refusal names the number it read, which is all the owner needs
    to set the variable. A read that failed is a different case and is answered by
    the caller, because an account that was never read cannot be the wrong
    account.
    """
    if not number:
        raise AccountMismatch(
            "the account's number could not be read, so the run cannot prove which "
            "account the keys reach and it stopped"
        )
    if not expected:
        raise AccountMismatch(
            f"the keys reach account {number}, and {ACCOUNT_ID_ENV} is not set, so "
            "the run cannot prove it is the account the owner named: set "
            f"{ACCOUNT_ID_ENV} to {number} on Render and in .env"
        )
    if number.strip() != str(expected).strip():
        raise AccountMismatch(
            f"the keys reach account {number} but {ACCOUNT_ID_ENV} names "
            f"{str(expected).strip()}: the run stopped before sizing a book or "
            "building any order"
        )
    return f"account {number} matches {ACCOUNT_ID_ENV}"


def open_orders(client) -> list[dict[str, str]]:
    """The account's working orders, as an id and a symbol each.

    An establishment evening buys the whole book from flat, so an order already
    working at the broker is a position that has not settled yet: establishing
    over it would buy names the account is in the middle of buying or selling, and
    the account's own answers (positions flat, orders busy) are the evidence. The
    read is made only when the run would establish, so an ordinary evening spends
    no request on it.
    """
    from alpaca.trading.enums import QueryOrderStatus  # type: ignore
    from alpaca.trading.requests import GetOrdersRequest  # type: ignore

    request = GetOrdersRequest(status=QueryOrderStatus.OPEN)
    return [
        {
            "id": str(getattr(order, "id", "")),
            "symbol": str(getattr(order, "symbol", "")),
        }
        for order in client.get_orders(filter=request)
    ]


def account_figures(account: Any) -> dict[str, float | None]:
    """The account's own numbers: its equity and its cash, or None.

    Alpaca sends both as strings. A missing or unparseable figure answers None
    rather than zero: an account whose equity could not be read is not an account
    worth nothing, and a zero would size a book of no size at all. Equity is the
    account's whole value, cash plus positions, and it is the number the book is
    sized from.
    """
    return {
        "equity": _account_number(account, "equity"),
        "cash": _account_number(account, "cash"),
    }


def _account_number(account: Any, name: str) -> float | None:
    """One field of the account, as a finite float, or None."""
    value = getattr(account, name, None)
    if value is None:
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def verify_account(client) -> dict[str, object]:
    """Read the paper account: its number, its internal id and whether it holds.

    The number is printed by `scripts/verify_account.py` for the owner to copy
    into `EFB_ALPACA_ACCOUNT_ID`; the id is kept beside it because it is what the
    broker's own order records carry.
    """
    account = client.get_account()
    account_id = str(getattr(account, "id", ""))
    positions = client.get_all_positions()
    return {
        "account_number": account_number(account),
        "account_id": account_id,
        "matches_account_id_env": (
            account_number(account) == str(os.environ.get(ACCOUNT_ID_ENV, "")).strip()
        ),
        "n_positions": len(positions),
        "empty": len(positions) == 0,
    }


def require_empty_account(client) -> dict[str, object]:
    """Raise unless the paper account holds nothing.

    The first live order must start from a clean book, so the account is
    checked empty before any submission. A non-empty account would mix
    someone else's positions into EFB's attribution.
    """
    state = verify_account(client)
    if not state["empty"]:
        raise RuntimeError(
            f"refusing to trade: paper account {state['account_id']} already "
            f"holds {state['n_positions']} positions"
        )
    return state


def whole_share_quantization(
    rows: pd.DataFrame, prices: dict[str, float], nav: float
) -> dict[str, object]:
    """The whole-share rounding effect of one proposal.

    Shorts must be whole shares (Alpaca paper rejects fractional
    sell-to-open), so every target notional is quantized to integer shares
    at the proposal close. Returns the gross-weight error from rounding,
    the count of long targets rounding to zero shares, the same for shorts,
    and the per-name distribution: the error is driven by the smallest
    targets, so the zero-share count is reported against each weight decile
    rather than only as a total.
    """
    gross_error = 0.0
    long_zero = 0
    short_zero = 0
    per_name: list[dict[str, object]] = []
    for row in rows.itertuples(index=False):
        price = prices.get(str(row.ticker), 0.0)
        # A name the map lacks is absent and a name the vendor returned with no
        # print is NaN; `NaN <= 0` is False, so the comparison alone let a NaN
        # reach the division and stop the 2026-11-02 evening. One predicate,
        # written so both answers are skips.
        if not (price > 0):
            continue
        target_notional = float(row.weight) * nav
        shares = int(abs(target_notional) / price)
        rounded_notional = shares * price * (1.0 if target_notional >= 0 else -1.0)
        error = abs(rounded_notional - target_notional)
        gross_error += error
        if shares == 0:
            if target_notional >= 0:
                long_zero += 1
            else:
                short_zero += 1
        per_name.append(
            {
                "ticker": str(row.ticker),
                "weight": float(row.weight),
                "target_notional": target_notional,
                "shares": shares,
                "rounding_error_usd": error,
                "rounding_error_pct_of_target": (
                    error / abs(target_notional) if target_notional else 0.0
                ),
                "rounds_to_zero": shares == 0,
            }
        )
    frame = pd.DataFrame(per_name)
    return {
        "nav": float(nav),
        "gross_weight_error": gross_error / nav if nav else 0.0,
        "gross_notional_error_usd": gross_error,
        "long_targets_rounding_to_zero": long_zero,
        "short_targets_rounding_to_zero": short_zero,
        "distribution": _quantization_distribution(frame),
    }


def _quantization_distribution(frame: pd.DataFrame) -> dict[str, object]:
    """The per-name rounding error and zero-share counts by weight decile."""
    if frame.empty:
        return {"n": 0}
    error = frame["rounding_error_usd"]
    decile = pd.qcut(frame["weight"].abs(), 10, labels=False, duplicates="drop") + 1
    zero_by_decile = {
        int(d): int(sub["rounds_to_zero"].sum()) for d, sub in frame.groupby(decile)
    }
    quantiles = (0.0, 0.25, 0.5, 0.75, 0.9, 0.99, 1.0)
    return {
        "n": int(len(frame)),
        "rounding_error_usd_quantiles": {
            str(q): float(error.quantile(q)) for q in quantiles
        },
        "rounding_error_pct_of_target_quantiles": {
            str(q): float(frame["rounding_error_pct_of_target"].quantile(q))
            for q in quantiles
        },
        "zero_share_count_by_weight_decile": zero_by_decile,
    }


def enum_value(value: Any) -> Any:
    """The plain value behind an alpaca-py enum, or the value itself.

    alpaca-py returns pydantic enums: `PositionSide.SHORT`, `OrderSide.SELL`,
    `OrderStatus.ACCEPTED`. Their `str()` is "PositionSide.SHORT", not "short", so
    a comparison against a string silently fails. Reading `.value` is what makes
    the comparison work, and a plain string, a number, or None passes through
    unchanged, which is what the fake clients and the tests hand in.
    """
    return getattr(value, "value", value)


def position_book(
    client, dry_run: bool = DRY_RUN_DEFAULT
) -> tuple[dict[str, float], dict[str, float]]:
    """({ticker: signed notional}, {ticker: signed quantity}) in one read.

    Positive is long, negative is short, absent means flat. The sign comes from
    `side`, read by value (`getattr(x, "value", x)`, never `str(x)`), because that
    is the broker's own statement of the direction. A nonzero quantity that
    disagrees with the side raises rather than picking one: the two reads of the
    same position cannot both be right, and a sign taken from the wrong one flips
    every close. A zero quantity is not a disagreement, so a position reported
    with qty 0 still takes its sign from the side. A missing `market_value` raises
    too, because treating it as zero would size a close at nothing.

    The quantity is what a close is sized from: a full close must send the exact
    held quantity, and the broker's own position is the only place that number
    comes from. No quantity contributes zero, and a close then falls back to the
    trade's own notional over the close price.

    Dry run returns two empty dicts without calling Alpaca.
    """
    if dry_run:
        return {}, {}
    notional: dict[str, float] = {}
    quantity: dict[str, float] = {}
    for pos in client.get_all_positions():
        symbol = str(pos.symbol)
        side = str(enum_value(getattr(pos, "side", ""))).lower()
        if side not in ("long", "short"):
            raise ValueError(f"{symbol}: unknown position side {side!r}")
        sign = -1.0 if side == "short" else 1.0
        raw = getattr(pos, "qty", None)
        number = 0.0 if raw is None else float(raw)
        if number != 0.0 and (number > 0) != (sign > 0):
            raise ValueError(
                f"{symbol}: side {side!r} disagrees with quantity {number!r}"
            )
        market_value = getattr(pos, "market_value", None)
        if market_value is None:
            raise ValueError(f"{symbol}: the position carries no market_value")
        notional[symbol] = sign * abs(float(market_value))
        quantity[symbol] = sign * abs(number)
    return notional, quantity


def get_positions(client, dry_run: bool = DRY_RUN_DEFAULT) -> dict[str, float]:
    """{ticker: signed notional} for the current paper positions."""
    return position_book(client, dry_run)[0]


# The activity feed answers one page at a time, oldest first, so a busy session is
# several requests. The cap is a stop against a client that keeps handing back a
# full page rather than a budget: a fold with more activities than this in the
# window is reported as *not read*, because a partial list would read as "nothing
# explains the exit" and that is the one answer this read exists to rule out.
ACTIVITY_PAGE_SIZE = 100
ACTIVITY_MAX_PAGES = 50


def _activity_page(url: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    """One page of the activity feed, straight from the REST endpoint.

    `alpaca-py` 0.44 binds no client method for this endpoint, so it is read as
    the request it is, with the same paper keys and the same deadline as every
    other broker read in this module.
    """
    import urllib.request

    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=VENDOR_TIMEOUT_SECONDS) as response:
        body = response.read().decode("utf-8")
    return list(json.loads(body) if body.strip() else [])


def activity_stamp(row: dict[str, Any]) -> str:
    """One activity's own instant, as the ISO string the window compares against.

    The feed's `after`/`until` bound an activity by one of three fields depending
    on its type - a fill carries `transaction_time`, a fee only `date` and
    `created_at` - and a fee dated in an earlier window is served inside a later
    one. The caller filters on this rather than trusting the bound, so an activity
    from before the window cannot be read as having happened inside it.
    """
    for field in ("transaction_time", "created_at", "date"):
        value = str(row.get(field) or "").strip()
        if value:
            return value
    return ""


def account_activities(
    after: Any,
    until: Any,
    *,
    fetch: Callable[[str, dict[str, str]], list[dict[str, Any]]] | None = None,
    page_size: int = ACTIVITY_PAGE_SIZE,
    max_pages: int = ACTIVITY_MAX_PAGES,
) -> list[dict[str, Any]]:
    """Every account activity the broker recorded in a window, oldest first.

    The feed is the broker's own statement of what it did to the account outside
    the loop's orders: a transfer, a corporate action, a dividend, or a fill the
    loop never sent. It is read for one question - did anything other than this
    run's own orders move a position - so the rows are returned whole and the
    caller decides what they explain.

    A window is inclusive of `after`, and an activity whose own instant falls
    before it is dropped: the service serves a fee dated in an earlier window
    inside a later one, and an activity counted twice could explain away an exit
    in the wrong session. A read that cannot be completed raises, and the caller
    says the feed was not read rather than reporting it silent.
    """
    key = os.environ.get("EFB_ALPACA_PAPER_API_KEY", "").strip()
    secret = os.environ.get("EFB_ALPACA_PAPER_SECRET_KEY", "").strip()
    if not key or not secret:
        raise RuntimeError(
            "reading the activity feed needs the paper keys, from "
            "EFB_ALPACA_PAPER_API_KEY and EFB_ALPACA_PAPER_SECRET_KEY only"
        )
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    reader = fetch or _activity_page
    start = str(after)
    rows: list[dict[str, Any]] = []
    token = ""
    for _ in range(max_pages):
        query = {
            "after": start,
            "until": str(until),
            "direction": "asc",
            "page_size": str(page_size),
        }
        if token:
            query["page_token"] = token
        url = f"{PAPER_ENDPOINT}/v2/account/activities?{urlencode(query)}"
        page = list(reader(url, headers))
        rows.extend(
            row
            for row in page
            if isinstance(row, dict) and activity_stamp(row) >= start
        )
        if len(page) < page_size:
            return rows
        token = str(page[-1].get("id") or "")
        if not token:
            return rows
    raise RuntimeError(
        f"the activity feed served {max_pages} full pages between {after} and "
        f"{until}, so it was not read to its end"
    )


def activity_symbols(after: Any, until: Any, **kwargs: Any) -> set[str]:
    """The symbols the broker's own feed mentions in a window.

    An empty set is "the feed answered and said nothing about any of these names",
    which is the answer a silent removal is left with; the symbols are read by
    name rather than by id because the loop's book is keyed by ticker.
    """
    return {
        str(row.get("symbol") or "").strip().upper()
        for row in account_activities(after, until, **kwargs)
        if str(row.get("symbol") or "").strip()
    }


def _side_word(trade_notional: float) -> str:
    """The side an order's signed change implies: buys positive, sells negative."""
    return "buy" if trade_notional >= 0 else "sell"


def find_existing_order(client: Any, ticket: str) -> Any | None:
    """The broker's order carrying this deterministic id, or None.

    A rerun must not place a second order for a leg the first attempt already
    sent. Alpaca would refuse the duplicate id, but that refusal is noise the run
    then has to explain; looking the id up first turns the rerun into a
    resolution of the order that already exists. A client that cannot be asked
    (no such method) answers None, which is the normal first attempt, and a
    lookup that raises is treated the same way: "not found" is the expected
    answer, not a failure.
    """
    lookup = getattr(client, "get_order_by_client_id", None)
    if lookup is None:
        return None
    try:
        return lookup(ticket)
    except Exception:  # noqa: BLE001 - not found is the normal answer
        return None


def read_order(client: Any, order_id: str) -> Any:
    """The broker's own record of one order, by the id the evening recorded.

    Read by `broker_order_id` rather than by the client ticket, because the two
    answer different questions: the ticket is the loop's name for a leg it meant
    to send, and the broker keeps it for the orders it accepted, while the id is
    the broker's own record of the order that arrived. A leg the loop refused at
    a guard or never sent has no id, and is not looked up at all.

    Unlike `find_existing_order` this raises, and the caller decides: a lookup
    for a rerun expects "not found", while an order whose fate cannot be read is
    a question to answer rather than an order that did not fill.
    """
    reader = getattr(client, "get_order_by_id", None)
    if reader is None:
        raise LookupError(f"the client cannot read an order by id ({order_id!r})")
    if not order_id:
        raise LookupError("no order id to read")
    return reader(order_id)


def _resolved_fill(order: Any, ticket: str, existing: Any, intent: str) -> Fill:
    """The record for a leg the broker already held under this id."""
    price = 0.0
    if getattr(existing, "filled_avg_price", None) is not None:
        price = float(existing.filled_avg_price)
    filled_notional = 0.0
    if getattr(existing, "filled_qty", None) is not None:
        filled_notional = abs(float(existing.filled_qty) * price)
    status = (
        str(enum_value(getattr(existing, "status", "")) or "").upper() or "ACCEPTED"
    )
    return Fill(
        ticker=order.ticker,
        order_id=str(getattr(existing, "id", "")),
        intended_notional=order.trade_notional,
        filled_notional=filled_notional,
        fill_price=price,
        status=status,
        detail="already submitted: resolved from the broker by client_order_id",
        intent=intent,
        client_order_id=ticket,
        resolved=True,
    )


def _close_quantity(order: Any, price: float, intent: str) -> float:
    """The shares a close leg sends.

    A full close sends the **exact held quantity** the broker reports, fractional
    included, so the position lands on zero rather than on a rounding remainder.

    A partial **cover** has no such quantity to take, so its size is the trade's
    own notional over the close price, rounded **down** to whole shares. Down, not
    nearest: a cover that buys one share more than the position holds does not
    reduce the short, it closes it and can leave the book long in a name whose
    target is still short, which is a position the run never chose. Whole shares,
    because a half-covered short is a size the sizing step never asked for and
    cannot reason about.

    A partial **long** decrease keeps the fractional size it has always had.
    Selling part of a share cannot turn the position into a short while the target
    still holds shares, and flooring a small trim would round it away entirely and
    skip a leg that should trade.
    """
    held = abs(float(order.held_quantity or 0.0))
    if order.target_notional == 0.0 and held:
        return held
    if price <= 0:
        return 0.0
    raw = abs(float(order.trade_notional)) / price
    if intent == INTENT_BUY_TO_CLOSE:
        return float(math.floor(raw))
    return raw


def submit_market_orders(
    orders,
    client,
    prices: dict[str, float],
    short_cache: dict[str, dict[str, bool]] | None = None,
    close: Any = None,
    throttle: Throttle | None = None,
    id_prefix: str = "efb",
    resolver: SymbolResolver | None = None,
    quote_client: Any = None,
) -> list[Fill]:
    """Submit market orders, one record per intended leg, and do not poll.

    Each leg carries an Alpaca **position intent**, derived from held and target
    when the caller did not set one: `BUY_TO_OPEN` for a long increase (a notional
    order), `SELL_TO_CLOSE` for a long decrease or close (a quantity order),
    `SELL_TO_OPEN` for a new or larger short (whole shares), and `BUY_TO_CLOSE` for
    a short cover (a quantity order). The long decrease and every close send a
    quantity, and a full close sends the broker's exact held quantity. The
    `shortable` and `easy_to_borrow` checks run only on `SELL_TO_OPEN`: a sell that
    closes a long is not a short.

    Nothing polls for a fill. Submitted after the close, a DAY order the broker
    accepts stays accepted or new until the next open, and that acceptance is
    success: the leg's record is the broker's own status, and the fills are
    reconciled the next evening from the broker's positions. A refusal or rejection
    is recorded with its reason code and makes the run incomplete; a broker
    rejection (`APIError`) lets the book keep trading, while a transport-class
    failure halts and the legs after it are recorded `SKIPPED_AFTER_HALT`.

    Every leg carries a deterministic `client_order_id`, under `id_prefix` so a
    smoke order can never collide with the book's. A rerun looks every leg's id up
    first and resolves the orders the broker already holds, before it submits
    anything. Submissions are spaced by `throttle` to stay under the rate limit.
    """
    from alpaca.trading.enums import (  # type: ignore
        OrderSide,
        PositionIntent,
        TimeInForce,
    )
    from alpaca.trading.requests import MarketOrderRequest  # type: ignore

    intent_enum = {
        INTENT_BUY_TO_OPEN: PositionIntent.BUY_TO_OPEN,
        INTENT_BUY_TO_CLOSE: PositionIntent.BUY_TO_CLOSE,
        INTENT_SELL_TO_OPEN: PositionIntent.SELL_TO_OPEN,
        INTENT_SELL_TO_CLOSE: PositionIntent.SELL_TO_CLOSE,
    }
    time_in_force = TimeInForce(NEXT_OPEN_TIF)
    cache = {} if short_cache is None else short_cache
    pace = throttle if throttle is not None else Throttle()

    def _intent_for(order: Any) -> str:
        # The held book is derivable from the leg itself: trade = target - held.
        held = order.target_notional - order.trade_notional
        return order.intent or position_intent(held, order.target_notional)

    # The deterministic ticket for every leg, and the broker's answer for it. All
    # lookups happen before the first submission: that is what "resolve the rerun
    # first" buys, a crash after one leg can never lead a later pass to send a
    # second copy of an earlier one. The lookups are requests to the same API and
    # are paced like the submissions, or a large book's rerun would spend its
    # rate-limit budget before it sent a leg.
    tickets = {
        order.ticker: client_order_id(
            close, order.ticker, _side_word(order.trade_notional), prefix=id_prefix
        )
        for order in orders
    }
    existing: dict[str, Any | None] = {}
    for order in orders:
        pace.wait()
        existing[order.ticker] = find_existing_order(client, tickets[order.ticker])

    # The symbol each leg is actually sent under, and whether the broker carries
    # the ticker at all. Resolved before the first submission for the same reason
    # the tickets are: a leg whose identity cannot be established must be recorded
    # with its reason rather than discovered halfway through the book.
    resolver = SymbolResolver(client) if resolver is None else resolver
    symbols: dict[str, SymbolResolution] = {
        order.ticker: resolver.resolve(order.ticker) for order in orders
    }

    # One quote request for the whole book, read just before the first submission and
    # kept for every leg that goes out after it. The loop submits within a few minutes,
    # so one read is the price the book actually saw; a per-leg read would double the
    # request count in a loop that is rate limited, for a spread that has not moved.
    # A failure here is recorded as an absent quote and never stops the book.
    quotes: dict[str, dict[str, Any]] = {}
    if quote_client is not False:
        try:
            quotes = latest_quotes(
                [order.ticker for order in orders], client=quote_client or None
            )
        except Exception as exc:  # noqa: BLE001 - a read that must not stop the book
            logger.warning(
                "the order-time quote could not be read, so the legs carry none: "
                "%s: %s",
                type(exc).__name__,
                exc,
            )
            quotes = {}

    fills: list[Fill] = []
    halted = False
    for order in orders:
        trade = order.trade_notional
        notional = abs(trade)
        ticket = tickets[order.ticker]
        intent = _intent_for(order)
        if not intent:
            # The leg does not move: it is not an order, so there is nothing to
            # record. `target_orders` never emits one.
            continue
        if existing[order.ticker] is not None:
            fills.append(_resolved_fill(order, ticket, existing[order.ticker], intent))
            continue
        if halted:
            fills.append(
                _skipped(
                    order.ticker,
                    trade,
                    REASON_SKIPPED_AFTER_HALT,
                    "the run halted on an unknown-state submit failure",
                    intent,
                )
            )
            continue
        resolution = symbols[order.ticker]
        if resolution.inactive:
            # The broker carries the asset and reports it retired, so no side of this
            # leg can ever be sent: not the close, not a reversal's second half, not a
            # guard trade, not a remainder. It is recorded with the broker's own reason
            # and the code puts it in the owed-and-never-resent column, so tomorrow
            # does not try again and the message says so.
            fills.append(
                _skipped(
                    order.ticker,
                    trade,
                    REASON_ASSET_INACTIVE,
                    resolution.detail,
                    intent,
                )
            )
            continue
        if resolution.missing:
            # The broker's feed carries no asset for this ticker under any symbol,
            # so an order here is refused every evening and purchases nothing but a
            # nightly rejection. It is recorded with the code that says so and named
            # in the email, which is the whole point: the alternative is a red
            # herring in every run's record for the life of the book.
            fills.append(
                _skipped(
                    order.ticker,
                    trade,
                    REASON_SYMBOL_NOT_FOUND,
                    resolution.detail,
                    intent,
                )
            )
            continue
        symbol = resolution.symbol or order.ticker
        price = prices.get(order.ticker, 0.0)
        if intent == INTENT_BUY_TO_OPEN:
            request = MarketOrderRequest(
                symbol=symbol,
                notional=round(notional, 2),
                side=OrderSide.BUY,
                time_in_force=time_in_force,
                client_order_id=ticket,
                position_intent=intent_enum[intent],
            )
        elif intent in (INTENT_SELL_TO_CLOSE, INTENT_BUY_TO_CLOSE):
            qty = _close_quantity(order, price, intent)
            if qty <= 0:
                # A cover that rounds down to no whole share cannot be sent as the
                # fractional size it was sized at, and it must not be rounded up to
                # the one share that would close more than the run asked for.
                if intent == INTENT_BUY_TO_CLOSE and price > 0:
                    fills.append(
                        _skipped(
                            order.ticker,
                            trade,
                            REASON_COVER_UNDER_ONE_SHARE,
                            f"{notional:.2f} at {price:.4f} is under one whole "
                            "share, so the cover cannot be sent without "
                            "covering more of the short than was sized",
                            intent,
                        )
                    )
                    continue
                fills.append(
                    _skipped(
                        order.ticker,
                        trade,
                        REASON_CLOSE_QTY_UNKNOWN,
                        "no price and no broker quantity to size the close",
                        intent,
                    )
                )
                continue
            request = MarketOrderRequest(
                symbol=symbol,
                qty=qty,
                side=(
                    OrderSide.SELL if intent == INTENT_SELL_TO_CLOSE else OrderSide.BUY
                ),
                time_in_force=time_in_force,
                client_order_id=ticket,
                position_intent=intent_enum[intent],
            )
        elif intent == INTENT_SELL_TO_OPEN:
            # The flags are the broker's own, so they are read for the symbol the
            # order will actually carry rather than for the loop's spelling of it.
            refusal = short_refusal(client, symbol, cache)
            if refusal is not None:
                code, detail = refusal
                fills.append(_skipped(order.ticker, trade, code, detail, intent))
                continue
            qty = int(notional / price) if price > 0 else 0
            if qty < 1:
                fills.append(
                    _skipped(
                        order.ticker,
                        trade,
                        REASON_QTY_ROUNDS_TO_ZERO,
                        f"{notional:.2f} at {price:.4f} rounds to zero shares",
                        intent,
                    )
                )
                continue
            request = MarketOrderRequest(
                symbol=symbol,
                qty=qty,
                side=OrderSide.SELL,
                time_in_force=time_in_force,
                client_order_id=ticket,
                position_intent=intent_enum[intent],
            )
        else:  # pragma: no cover - the four intents above are exhaustive
            raise RuntimeError(f"unknown position intent {intent!r}")
        pace.wait()
        try:
            submitted = client.submit_order(order_data=request)
        except Exception as exc:  # noqa: BLE001 - classified, never propagated
            code, halts = classify_submit_failure(exc)
            fills.append(
                Fill(
                    ticker=order.ticker,
                    order_id="",
                    intended_notional=trade,
                    filled_notional=0.0,
                    fill_price=0.0,
                    status=SKIPPED,
                    reason_code=code,
                    detail=f"{type(exc).__name__}: {exc}",
                    intent=intent,
                    client_order_id=ticket,
                )
            )
            halted = halted or halts
            continue

        # The broker's own status is the record. Accepted or new is success: the
        # order is queued for the next open, and there is nothing to poll for. A
        # fill only if the broker filled it on the spot.
        status = (
            str(enum_value(getattr(submitted, "status", "")) or "").upper()
            or "ACCEPTED"
        )
        fill_price = 0.0
        filled_notional = 0.0
        if status == "FILLED":
            if getattr(submitted, "filled_avg_price", None) is not None:
                fill_price = float(submitted.filled_avg_price)
            if getattr(submitted, "filled_qty", None) is not None:
                filled_notional = abs(float(submitted.filled_qty) * fill_price)
        fills.append(
            Fill(
                ticker=order.ticker,
                order_id=str(getattr(submitted, "id", "")),
                intended_notional=trade,
                filled_notional=filled_notional,
                fill_price=fill_price,
                status=status,
                intent=intent,
                client_order_id=ticket,
                # Only when the broker spells it differently: the empty string is
                # the ordinary case, and the caller reads a non-empty one as the
                # rename to name in the email.
                broker_symbol=symbol if symbol != order.ticker else "",
                # What the order saw when it went out. Absent is recorded as absent:
                # a leg whose quote could not be read is not a leg that traded at the
                # mid, and `scripts/cost_split.py` splits only where a quote exists.
                submitted_bid=(quotes.get(order.ticker) or {}).get("bid"),
                submitted_ask=(quotes.get(order.ticker) or {}).get("ask"),
                submitted_mid=(quotes.get(order.ticker) or {}).get("mid"),
                quoted_at=(quotes.get(order.ticker) or {}).get("quoted_at", ""),
            )
        )
    return fills


# --- corporate actions and a close, from the market-data API -----------------
#
# The same paper keys reach the market-data endpoints, so the corporate-actions
# read and the one-session close read authenticate exactly as the trading client
# does and never from a file. Both are reads, so neither is behind the dry-run
# guard that protects *submission*: an evening that is not trading still has to
# know a spin-off happened, because it decides what the appended session's return
# is.


def latest_quotes(symbols: list[str], client: Any = None) -> dict[str, dict[str, Any]]:
    """The latest bid, ask and mid per symbol, and when the quote was read.

    One request for the whole list, because the submission loop is rate limited and a
    quote per leg would double its request count. The mid is computed here rather than
    by the vendor so the three numbers cannot disagree about which quote they came
    from. A symbol with no quote is absent from the answer instead of being zero: a
    skipped quote is not a tight spread, and `scripts/cost_split.py` reads an absent
    quote as "not recorded".

    The read is best-effort by design. It runs inside the submission loop, where a
    market-data failure must not stop the book from trading, so the caller catches
    and records the absence.
    """
    if not symbols:
        return {}
    try:
        from alpaca.data.historical import StockHistoricalDataClient  # type: ignore
        from alpaca.data.requests import StockLatestQuoteRequest  # type: ignore
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise RuntimeError("the quote read needs alpaca-py; install it") from exc
    reader = (
        client if client is not None else StockHistoricalDataClient(*data_credentials())
    )
    request = StockLatestQuoteRequest(symbol_or_symbols=sorted(set(symbols)))
    quotes = reader.get_stock_latest_quote(request)
    stamp = pd.Timestamp.now(tz="UTC").isoformat()
    out: dict[str, dict[str, Any]] = {}
    for symbol, quote in dict(quotes).items():
        bid = _positive_or_none(getattr(quote, "bid_price", None))
        ask = _positive_or_none(getattr(quote, "ask_price", None))
        if bid is None or ask is None:
            continue
        out[str(symbol)] = {
            "bid": bid,
            "ask": ask,
            "mid": (bid + ask) / 2.0,
            "quoted_at": stamp,
        }
    return out


def _positive_or_none(value: Any) -> float | None:
    """A quote price, or None when it is absent, zero or unusable."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def data_credentials() -> tuple[str, str]:
    """The paper key and secret, or a named error when one is missing."""
    key = os.environ.get("EFB_ALPACA_PAPER_API_KEY", "").strip()
    secret = os.environ.get("EFB_ALPACA_PAPER_SECRET_KEY", "").strip()
    if not key or not secret:
        raise RuntimeError(
            "the Alpaca market-data read needs EFB_ALPACA_PAPER_API_KEY and "
            "EFB_ALPACA_PAPER_SECRET_KEY"
        )
    return key, secret


def corporate_actions_client():
    """The corporate-actions read client, from the paper keys."""
    key, secret = data_credentials()
    try:
        from alpaca.data.historical.corporate_actions import CorporateActionsClient
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise RuntimeError(
            "the corporate-actions read needs alpaca-py; install it"
        ) from exc
    return CorporateActionsClient(api_key=key, secret_key=secret)


def bars_client():
    """The historical-bars read client, from the paper keys."""
    key, secret = data_credentials()
    try:
        from alpaca.data.historical import StockHistoricalDataClient
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise RuntimeError("the bars read needs alpaca-py; install it") from exc
    return StockHistoricalDataClient(api_key=key, secret_key=secret)


def spin_offs(
    symbols: list[str],
    session: Any,
    client: Any | None = None,
    window_days: int = 1,
) -> list[dict[str, Any]]:
    """Every spin-off the vendor reports with `session` as its ex-date.

    One request for the whole list, then filtered here to the exact day: the
    endpoint takes a window, and the ex-date is what decides whether the action has
    happened to tonight's session. Each record is a plain dict, so nothing outside
    this module has to know the vendor's object shapes.

    A record whose ex-date is not the session is dropped rather than returned: a
    window that catches a neighbouring day must not be applied to this one.
    """
    names = sorted({str(name) for name in symbols if str(name)})
    if not names:
        return []
    from datetime import timedelta

    day = _as_date(session)
    request_data = {
        "symbols": names,
        "start": day - timedelta(days=window_days),
        "end": day + timedelta(days=window_days),
    }
    try:
        from alpaca.data.requests import (  # type: ignore[import-not-found]
            CorporateActionsRequest,
        )
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise RuntimeError(
            "the corporate-actions read needs alpaca-py; install it"
        ) from exc
    response = vendor_read(
        lambda: (client or corporate_actions_client()).get_corporate_actions(
            CorporateActionsRequest(**request_data)
        ),
        label=f"the spin-off lookup for {day}",
    )
    records: list[dict[str, Any]] = []
    for item in (getattr(response, "data", None) or {}).get("spin_offs") or []:
        ex_date = _as_date(getattr(item, "ex_date", None))
        if ex_date != day:
            continue
        records.append(
            {
                "parent": str(getattr(item, "source_symbol", "") or ""),
                "child": str(getattr(item, "new_symbol", "") or ""),
                "ex_date": ex_date,
                "source_rate": float(getattr(item, "source_rate", 0.0) or 0.0),
                "new_rate": float(getattr(item, "new_rate", 0.0) or 0.0),
            }
        )
    return sorted(records, key=lambda record: (record["parent"], record["child"]))


def closes_on(
    symbols: list[str], session: Any, client: Any | None = None
) -> dict[str, float]:
    """The close each symbol printed on one session, from the bars endpoint.

    One request for the whole list. The adjustment is RAW and the feed is SIP: a
    spun-off ticker's first session has no history to adjust, and the consolidated
    close is the official one (measured against the price vendor's own official
    closes on 99.9% of name-days, while the IEX feed differs by 2.2 bp at the
    median). A symbol the vendor does not answer for is simply absent, which the
    caller reads as a missing close rather than as a zero.
    """
    names = sorted({str(name) for name in symbols if str(name)})
    if not names:
        return {}
    from datetime import datetime, timedelta

    try:
        from alpaca.data.enums import Adjustment, DataFeed  # type: ignore[import]
        from alpaca.data.requests import (  # type: ignore[import-not-found]
            StockBarsRequest,
        )
        from alpaca.data.timeframe import TimeFrame  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise RuntimeError("the bars read needs alpaca-py; install it") from exc
    day = _as_date(session)
    response = vendor_read(
        lambda: (client or bars_client()).get_stock_bars(
            StockBarsRequest(
                symbol_or_symbols=names,
                timeframe=TimeFrame.Day,
                start=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
                # Exclusive, as measured: the session being asked for needs the day
                # after it, or it is the one session missing from the answer.
                end=datetime.combine(
                    day + timedelta(days=1), datetime.min.time(), tzinfo=UTC
                ),
                feed=DataFeed.SIP,
                adjustment=Adjustment.RAW,
            )
        ),
        label=f"the bars read for {day}",
    )
    out: dict[str, float] = {}
    for symbol, bars in (getattr(response, "data", None) or {}).items():
        for bar in bars or []:
            stamp = getattr(bar, "timestamp", None)
            if stamp is None or _as_date(stamp) != day:
                continue
            close = float(bar.close)
            if math.isfinite(close) and close > 0:
                out[str(symbol)] = close
    return out


def _as_date(value: Any) -> Any:
    """`datetime.date` from a date, a datetime or an ISO string."""
    from datetime import date, datetime

    if value is None:
        raise ValueError("no date given")
    if isinstance(value, datetime):
        return value.astimezone(UTC).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    stamp = pd.Timestamp(str(value))
    return stamp.date()
