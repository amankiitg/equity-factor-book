"""The pending-deal filter and the one merger row the loop writes itself.

Owner decisions, 2026-12-15: a pending deal is one whose effective (ex) date has not
passed; only a plain **cash** deal whose tracked name is clearly the **target** is
written automatically; everything else - a stock deal, unpublished terms, swapped
roles - is flagged for the email instead. The target-only guard is unchanged. Every
fixture is a stub record of the shape `live.alpaca.merger_announcements` returns, so
nothing here touches the broker or the store.
"""

from __future__ import annotations

import pandas as pd

from live import corporate_actions, notify, pending_deals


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


AS_OF = "2026-12-15"


def test_only_the_target_is_filtered_and_the_acquirer_is_left_alone() -> None:
    """KMB buying Kenvue must not take KMB out of the book."""
    rows = pending_deals.deals(
        [_Record("KVUE", "KMB", cash=3.50, new_rate=0.14625, ex_date="2026-12-20")]
    )
    assert pending_deals.filter_targets(rows, ["KVUE", "KMB", "AAPL"], AS_OF) == {
        "KVUE": "pending acquisition, announced: KVUE by KMB"
    }


def test_pending_is_the_effective_date_not_the_subtype() -> None:
    """The date the target stops trading is the test; the subtype is not."""
    future = pending_deals.deals([_Record("XYZ", "ABC", ex_date="2026-12-20")])
    assert pending_deals.filter_targets(future, ["XYZ"], AS_OF)
    passed = pending_deals.deals(
        [_Record("XYZ", "ABC", subtype="merger_update", ex_date="2026-12-10")]
    )
    assert pending_deals.filter_targets(passed, ["XYZ"], AS_OF) == {}
    assert pending_deals.is_pending(passed[0], AS_OF) is False


def test_a_deal_on_its_effective_date_has_arrived() -> None:
    rows = pending_deals.deals([_Record("XYZ", "ABC", ex_date=AS_OF)])
    assert pending_deals.is_pending(rows[0], AS_OF) is False


def test_a_record_with_no_date_cannot_be_said_to_have_passed() -> None:
    rows = pending_deals.deals([_Record("KVUE", "KMB", subtype="merger_completion")])
    assert pending_deals.is_pending(rows[0], AS_OF) is True
    assert pending_deals.filter_targets(rows, ["KVUE"], AS_OF)


def test_drop_targets_keeps_order_and_reports_one_row_per_name() -> None:
    mapping = {"KVUE": "pending acquisition, announced: KVUE by KMB"}
    kept, dropped = pending_deals.drop_targets(["AAPL", "KVUE", "MSFT"], mapping)
    assert kept == ["AAPL", "MSFT"]
    assert dropped == [
        {"ticker": "KVUE", "reason": "pending acquisition, announced: KVUE by KMB"}
    ]


def test_a_plain_cash_deal_whose_target_is_in_the_universe_is_written() -> None:
    rows = pending_deals.deals(
        [_Record("AES", "ACQ", cash=12.5, ex_date="2026-12-02")]
    )
    written = pending_deals.automatic_rows(rows, AS_OF, ["AES", "AAPL"])
    assert written == [
        {
            "trade_date": "2026-12-02",
            "ticker": "AES",
            "effective_date": "2026-12-02",
            "factor": None,
            "source": "broker.announcement",
            "cross_check_ratio": None,
            "explained_by": "merger",
            "new_ticker": None,
            "source_rate": 1.0,
            "new_rate": None,
            "cash_per_share": 12.5,
        }
    ]
    merger = corporate_actions.mergers_from_rows(pd.DataFrame(written))[0]
    assert merger.cash_only and merger.cash_per_share == 12.5
    assert pending_deals.flagged(rows, AS_OF, ["AES", "AAPL"]) == []


def test_a_cash_and_stock_deal_is_flagged_not_written() -> None:
    rows = pending_deals.deals(
        [_Record("KVUE", "KMB", cash=3.50, new_rate=0.14625, ex_date="2026-11-02")]
    )
    assert pending_deals.automatic_rows(rows, AS_OF, ["KVUE"]) == []
    assert pending_deals.flagged(rows, AS_OF, ["KVUE"]) == [
        {
            "ticker": "KVUE",
            "acquirer": "KMB",
            "reason": "cash-and-stock deal, record it by hand",
            "terms": "0.14625 shares + $3.5 cash",
        }
    ]


def test_swapped_roles_are_flagged_and_never_written() -> None:
    rows = pending_deals.deals(
        [
            _Record("AAA", "BBB", cash=5.0, ex_date="2026-12-01"),
            _Record("BBB", "AAA", cash=5.0, ex_date="2026-12-01"),
        ]
    )
    assert pending_deals.automatic_rows(rows, AS_OF, ["AAA", "BBB"]) == []
    reasons = {row["ticker"]: row["reason"] for row in pending_deals.flagged(rows, AS_OF, ["AAA", "BBB"])}
    assert reasons == {
        "AAA": "the announcement names both sides, roles unclear",
        "BBB": "the announcement names both sides, roles unclear",
    }


def test_published_terms_absent_is_flagged() -> None:
    rows = pending_deals.deals([_Record("KVUE", "KMB", ex_date="2026-11-02")])
    assert pending_deals.automatic_rows(rows, AS_OF, ["KVUE"]) == []
    assert pending_deals.flagged(rows, AS_OF, ["KVUE"])[0]["reason"] == "terms not published"


def test_a_record_with_no_date_is_flagged() -> None:
    rows = pending_deals.deals([_Record("AES", "ACQ", cash=12.5)])
    assert pending_deals.automatic_rows(rows, AS_OF, ["AES"]) == []
    assert pending_deals.flagged(rows, AS_OF, ["AES"])[0]["reason"] == "no effective date on the announcement"


def test_a_pending_cash_deal_is_not_flagged_before_its_date() -> None:
    """The row is written on the date, so there is nothing to say yet."""
    rows = pending_deals.deals([_Record("AES", "ACQ", cash=12.5, ex_date="2026-12-20")])
    assert pending_deals.automatic_rows(rows, AS_OF, ["AES"]) == []
    assert pending_deals.flagged(rows, AS_OF, ["AES"]) == []


def test_a_deal_that_names_only_the_acquirer_is_never_written_or_flagged() -> None:
    rows = pending_deals.deals([_Record("AES", "ACQ", cash=12.5, ex_date="2026-12-02")])
    assert pending_deals.automatic_rows(rows, AS_OF, ["ACQ"]) == []
    assert pending_deals.flagged(rows, AS_OF, ["ACQ"]) == []


def test_the_update_and_the_later_completion_are_one_deal() -> None:
    rows = pending_deals.deals(
        [
            _Record("KVUE", "KMB", subtype="merger_completion", ex_date="2026-11-02"),
            _Record("KVUE", "KMB", cash=3.5, new_rate=0.14625, ex_date="2026-11-02"),
        ]
    )
    assert len(rows) == 1
    assert rows[0].priced_terms


def test_a_record_with_no_target_or_a_self_deal_is_skipped() -> None:
    assert pending_deals.deals([_Record("", "KMB"), _Record("KVUE", "KVUE")]) == []


def test_unreadable_numbers_are_not_terms() -> None:
    rows = pending_deals.deals(
        [_Record("KVUE", "KMB", cash=float("nan"), new_rate=float("nan"), ex_date="2026-11-02")]
    )
    assert rows[0].priced_terms is False
    assert rows[0].cash == 0.0
    assert rows[0].ratio is None


def test_the_flag_line_reads_for_a_person() -> None:
    body = notify.compose(
        status="ok",
        target_close="2026-12-15",
        dry_run=False,
        merger_flags=[
            {
                "ticker": "KVUE",
                "acquirer": "KMB",
                "reason": "cash-and-stock deal, record it by hand",
                "terms": "",
            }
        ],
    )
    assert "Merger row not written: KVUE by KMB (cash-and-stock deal, record it by hand)." in body
