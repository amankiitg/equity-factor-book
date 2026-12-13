"""The pending-deal filter and the automatic merger rows, on the deal shapes we know.

Two rules are pinned here and nothing else. The filter names the **target** of a
pending deal and never the acquirer, because the buyer keeps trading on its own
fundamentals while it pays; and a merger row appears only when the announcement
carries terms **and** its effective date has arrived, because a row written early
nulls the returns of a name that is still printing. Every fixture is a stub record of
the shape `live.alpaca.pending_acquisitions` already reads, so nothing here touches
the broker or the store.
"""

from __future__ import annotations

import pandas as pd

from live import corporate_actions, pending_deals


class _SubType:
    def __init__(self, value: str) -> None:
        self.value = value


class _Record:
    def __init__(
        self,
        target: str,
        acquirer: str = "",
        subtype: str = "merger_update",
        cash: float = 0.0,
        new_rate: float = 0.0,
        ex_date: str | None = None,
    ) -> None:
        self.target_symbol = target
        self.initiating_symbol = acquirer
        self.ca_sub_type = _SubType(subtype)
        self.cash = cash
        self.new_rate = new_rate
        if ex_date is not None:
            self.ex_date = ex_date


def test_only_the_target_is_filtered_and_the_acquirer_is_left_alone() -> None:
    """KMB buying Kenvue must not take KMB out of the book."""
    rows = pending_deals.deals([_Record("KVUE", "KMB", cash=3.50, new_rate=0.14625)])
    assert pending_deals.filter_targets(rows, ["KVUE", "KMB", "AAPL"]) == {
        "KVUE": "pending acquisition, announced: KVUE by KMB"
    }


def test_a_completion_is_not_pending_and_is_not_filtered() -> None:
    rows = pending_deals.deals([_Record("KVUE", "KMB", subtype="merger_completion")])
    assert pending_deals.filter_targets(rows, ["KVUE"]) == {}


def test_a_record_naming_only_the_acquirer_filters_nobody() -> None:
    """The acquirer side is a name in the mail, never a reason to leave the book.

    The row is still the target's: the target's series ends whether or not the book
    holds it, and a book that only holds the buyer still has to price the seller's
    completion session when it reads the panel.
    """
    rows = pending_deals.deals([_Record("KVUE", "KMB", cash=3.5, new_rate=0.1, ex_date="2026-11-02")])
    assert pending_deals.filter_targets(rows, ["KMB"]) == {}
    written = pending_deals.merger_rows(rows, "2026-12-12")
    assert [row["ticker"] for row in written] == ["KVUE"]
    assert written[0]["new_ticker"] == "KMB"


def test_drop_targets_keeps_order_and_reports_one_row_per_name() -> None:
    mapping = {"KVUE": "pending acquisition, announced: KVUE by KMB"}
    kept, dropped = pending_deals.drop_targets(["AAPL", "KVUE", "MSFT"], mapping)
    assert kept == ["AAPL", "MSFT"]
    assert dropped == [
        {"ticker": "KVUE", "reason": "pending acquisition, announced: KVUE by KMB"}
    ]


def test_a_record_without_terms_writes_no_row() -> None:
    """The KVUE completion record carried cash=0.0 and new_rate=0.0."""
    rows = pending_deals.deals(
        [_Record("KVUE", "KMB", subtype="merger_completion", ex_date="2026-11-02")]
    )
    assert pending_deals.merger_rows(rows, "2026-12-12") == []


def test_a_record_whose_date_has_not_arrived_writes_no_row() -> None:
    rows = pending_deals.deals(
        [_Record("XYZ", "ABC", cash=10.0, new_rate=0.5, ex_date="2026-12-20")]
    )
    assert pending_deals.merger_rows(rows, "2026-12-12") == []
    assert pending_deals.merger_rows(rows, "2026-12-20"), "the effective session itself"


def test_the_row_is_the_one_the_rebuild_reads_back() -> None:
    """The shape is the append path's shape, so one reader reads both."""
    rows = pending_deals.deals(
        [_Record("KVUE", "KMB", cash=3.50, new_rate=0.14625, ex_date="2026-11-02")]
    )
    written = pending_deals.merger_rows(rows, "2026-12-12")
    assert written == [
        {
            "trade_date": "2026-11-02",
            "ticker": "KVUE",
            "effective_date": "2026-11-02",
            "factor": 0.14625,
            "source": "broker.announcement",
            "cross_check_ratio": None,
            "explained_by": "merger",
            "new_ticker": "KMB",
            "source_rate": 1.0,
            "new_rate": 0.14625,
            "cash_per_share": 3.5,
        }
    ]
    read_back = corporate_actions.mergers_from_rows(pd.DataFrame(written))
    assert len(read_back) == 1
    merger = read_back[0]
    assert (merger.target, merger.acquirer) == ("KVUE", "KMB")
    assert merger.acquirer_per_target == 0.14625
    assert merger.cash_per_share == 3.5
    assert merger.completion_date == pd.Timestamp("2026-11-02")
    assert merger.applicable


def test_a_cash_only_deal_is_read_back_as_the_cash_shape() -> None:
    """The 2026-12-02 AES and TECH closings: no acquirer line, one cash amount."""
    rows = pending_deals.deals([_Record("AES", cash=12.5, ex_date="2026-12-02")])
    written = pending_deals.merger_rows(rows, "2026-12-12")
    assert written[0]["factor"] is None
    assert written[0]["new_ticker"] is None
    merger = corporate_actions.mergers_from_rows(pd.DataFrame(written))[0]
    assert merger.cash_only
    assert merger.cash_per_share == 12.5


def test_the_update_and_the_later_completion_are_one_deal() -> None:
    """The feed sends both; the record carrying terms is the one kept."""
    rows = pending_deals.deals(
        [
            _Record("KVUE", "KMB", subtype="merger_completion", ex_date="2026-11-02"),
            _Record("KVUE", "KMB", cash=3.5, new_rate=0.14625, ex_date="2026-11-02"),
        ]
    )
    assert len(rows) == 1
    assert rows[0].priced_terms
    assert len(pending_deals.merger_rows(rows, "2026-12-12")) == 1


def test_a_record_with_no_target_or_a_self_deal_is_skipped() -> None:
    assert pending_deals.deals([_Record("", "KMB"), _Record("KVUE", "KVUE")]) == []


def test_unreadable_numbers_are_not_terms() -> None:
    """A NaN rate is the feed not answering, not a zero-ratio deal."""
    rows = pending_deals.deals(
        [_Record("KVUE", "KMB", cash=float("nan"), new_rate=float("nan"), ex_date="2026-11-02")]
    )
    assert rows[0].priced_terms is False
    assert rows[0].cash == 0.0
    assert rows[0].ratio is None
    assert pending_deals.merger_rows(rows, "2026-12-12") == []
