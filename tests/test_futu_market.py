from __future__ import annotations

from types import SimpleNamespace

from hyper_futu_gap_trader.adapters.futu_market import (
    _normalize_order_book,
    _order_book_subscribe_kwargs,
)


def test_normalize_order_book_uses_top_bid_ask() -> None:
    quote = _normalize_order_book(
        {
            "code": "US.HOOD",
            "Bid": [(107.8, 100, 1, {})],
            "Ask": [(107.9, 100, 1, {})],
        },
        {"US.HOOD": "HOOD"},
        now_ms=123,
    )

    assert quote is not None
    assert quote.symbol == "HOOD"
    assert quote.bid == 107.8
    assert quote.ask == 107.9
    assert quote.provider_ts == 123


def test_normalize_order_book_rejects_crossed_book() -> None:
    quote = _normalize_order_book(
        {
            "code": "US.HOOD",
            "Bid": [(107.9, 100, 1, {})],
            "Ask": [(107.8, 100, 1, {})],
        },
        {"US.HOOD": "HOOD"},
        now_ms=123,
    )

    assert quote is None


def test_order_book_subscribe_kwargs_request_extended_session() -> None:
    class FakeQuoteContext:
        def subscribe(
            self,
            code_list,
            subtype_list,
            is_first_push=True,
            subscribe_push=True,
            is_detailed_orderbook=False,
            extended_time=False,
            session="N/A",
        ):
            return 0, None

    kwargs = _order_book_subscribe_kwargs(
        FakeQuoteContext(),
        ["US.HOOD"],
        SimpleNamespace(ORDER_BOOK="ORDER_BOOK"),
    )

    assert kwargs["code_list"] == ["US.HOOD"]
    assert kwargs["subtype_list"] == ["ORDER_BOOK"]
    assert kwargs["is_first_push"] is True
    assert kwargs["subscribe_push"] is True
    assert kwargs["extended_time"] is True
    assert kwargs["session"] in {"ALL", "ETH"}
