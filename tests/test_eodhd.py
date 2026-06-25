from __future__ import annotations

from hyper_futu_gap_trader.adapters.eodhd import EodhdQuoteStream
from hyper_futu_gap_trader.mappings import MarketMapping


def test_eodhd_quote_stream_normalizes_seconds_timestamp_to_ms() -> None:
    stream = EodhdQuoteStream(token="test", mappings=(MarketMapping("xyz:AAA", "AAA.US"),))

    quote = stream._normalize({"s": "AAA", "bp": 100, "ap": 100.1, "t": 1_780_000_000})

    assert quote is not None
    assert quote.provider_ts == 1_780_000_000_000


def test_eodhd_quote_stream_keeps_ms_timestamp() -> None:
    stream = EodhdQuoteStream(token="test", mappings=(MarketMapping("xyz:AAA", "AAA.US"),))

    quote = stream._normalize({"s": "AAA", "bp": 100, "ap": 100.1, "t": 1_780_000_000_123})

    assert quote is not None
    assert quote.provider_ts == 1_780_000_000_123
