from __future__ import annotations

from hyper_futu_gap_trader.adapters.hyperliquid_market import (
    HyperliquidBboPollStream,
    _quote_from_l2_snapshot,
)
from hyper_futu_gap_trader.mappings import MarketMapping


def test_quote_from_l2_snapshot_uses_top_of_book() -> None:
    quote = _quote_from_l2_snapshot(
        "xyz:HOOD",
        {
            "levels": [
                [{"px": "107.45", "sz": "1.2"}],
                [{"px": "107.50", "sz": "2.4"}],
            ],
        },
        now_ms=123,
    )

    assert quote is not None
    assert quote.symbol == "xyz:HOOD"
    assert quote.bid == 107.45
    assert quote.ask == 107.50
    assert quote.provider_ts == 123


def test_quote_from_l2_snapshot_rejects_empty_book() -> None:
    quote = _quote_from_l2_snapshot("xyz:HOOD", {"levels": [[], []]}, now_ms=123)

    assert quote is None


def test_hyperliquid_poll_stream_keeps_concurrency_limit() -> None:
    stream = HyperliquidBboPollStream(
        mappings=(MarketMapping("xyz:HOOD", "HOOD.US"),),
        max_concurrent_requests=3,
    )

    assert stream.max_concurrent_requests == 3
