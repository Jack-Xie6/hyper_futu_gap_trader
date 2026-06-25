from __future__ import annotations

from hyper_futu_gap_trader.mappings import DEFAULT_MAPPINGS


def test_default_mappings_use_top_50_liquid_xyz_symbols() -> None:
    assert len(DEFAULT_MAPPINGS) == 50

    hyper_symbols = [mapping.hyperliquid for mapping in DEFAULT_MAPPINGS]
    stock_symbols = [mapping.stock for mapping in DEFAULT_MAPPINGS]

    assert len(hyper_symbols) == len(set(hyper_symbols))
    assert len(stock_symbols) == len(set(stock_symbols))
    assert hyper_symbols[:5] == ["xyz:SPCX", "xyz:MU", "xyz:SNDK", "xyz:INTC", "xyz:DRAM"]
    assert "xyz:CL" not in hyper_symbols
    assert "xyz:CBRS" not in hyper_symbols
    assert "xyz:BIRD" not in hyper_symbols
    assert all(symbol.startswith("xyz:") for symbol in hyper_symbols)
    assert all(symbol.endswith(".US") for symbol in stock_symbols)
