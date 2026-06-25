from __future__ import annotations

import pytest

from hyper_futu_gap_trader.adapters.hyperliquid_trade import (
    HyperliquidTradeAdapter,
    SimulatedHyperliquidTradeAdapter,
)


@pytest.mark.asyncio
async def test_simulated_hyperliquid_buy_fills_without_real_order() -> None:
    broker = SimulatedHyperliquidTradeAdapter(leverage=5)

    await broker.connect()

    result = await broker.buy_hyper("xyz:NVDA", 1.25, 100.5, reduce_only=False)

    assert broker.leverage == 5
    assert result.venue == "hyperliquid-simulated"
    assert result.symbol == "xyz:NVDA"
    assert result.side == "buy"
    assert result.requested_qty == 1.25
    assert result.filled_qty == 1.25
    assert result.avg_price == 100.5
    assert result.fully_filled
    assert result.order_id is not None


@pytest.mark.asyncio
async def test_simulated_hyperliquid_sell_preserves_reduce_only_message() -> None:
    broker = SimulatedHyperliquidTradeAdapter()

    result = await broker.sell_hyper("xyz:NVDA", 2.0, 99.5, reduce_only=True)

    assert result.side == "sell"
    assert result.fully_filled
    assert "reduce_only=True" in result.message


def test_perp_dexs_for_includes_builder_dex_with_base_dex_first() -> None:
    perp_dexs = HyperliquidTradeAdapter._perp_dexs_for(("xyz:NVDA", "xyz:TSLA"))

    assert perp_dexs == ["", "xyz"]


def test_perp_dexs_for_dedupes_multiple_builder_dexs() -> None:
    perp_dexs = HyperliquidTradeAdapter._perp_dexs_for(("xyz:NVDA", "flx:NVDA", "xyz:TSLA"))

    assert perp_dexs == ["", "xyz", "flx"]


def test_perp_dexs_for_returns_none_for_plain_perp_symbols() -> None:
    assert HyperliquidTradeAdapter._perp_dexs_for(("BTC", "ETH")) is None
    assert HyperliquidTradeAdapter._perp_dexs_for(()) is None


def test_margin_dex_for_uses_single_builder_dex() -> None:
    assert HyperliquidTradeAdapter._margin_dex_for(("xyz:NVDA", "xyz:TSLA")) == "xyz"
    assert HyperliquidTradeAdapter._margin_dex_for(("BTC", "ETH")) == ""
    assert HyperliquidTradeAdapter._margin_dex_for(("xyz:NVDA", "BTC")) == ""


def test_load_only_isolated_symbols_reads_builder_dex_meta() -> None:
    class FakeInfo:
        def meta(self, dex: str = ""):
            assert dex == "xyz"
            return {
                "universe": [
                    {"name": "xyz:NVDA"},
                    {"name": "xyz:HOOD", "onlyIsolated": True},
                    {"name": "xyz:INTC", "marginMode": "noCross"},
                ]
            }

    adapter = HyperliquidTradeAdapter.__new__(HyperliquidTradeAdapter)
    adapter.info = FakeInfo()

    assert adapter._load_only_isolated_symbols(("xyz:NVDA", "xyz:HOOD", "xyz:INTC")) == {
        "xyz:HOOD",
        "xyz:INTC",
    }


def test_use_cross_margin_falls_back_to_isolated_for_no_cross_symbols() -> None:
    adapter = HyperliquidTradeAdapter.__new__(HyperliquidTradeAdapter)
    adapter.is_cross = True
    adapter.only_isolated_symbols = {"xyz:HOOD"}

    assert adapter._use_cross_margin("xyz:NVDA")
    assert not adapter._use_cross_margin("xyz:HOOD")

    adapter.is_cross = False

    assert not adapter._use_cross_margin("xyz:NVDA")


@pytest.mark.asyncio
async def test_available_notional_queries_configured_margin_dex() -> None:
    class FakeInfo:
        def __init__(self) -> None:
            self.calls = []

        def user_state(self, address: str, dex: str = ""):
            self.calls.append((address, dex))
            return {
                "crossMarginSummary": {
                    "accountValue": "100",
                    "totalMarginUsed": "20",
                }
            }

    adapter = HyperliquidTradeAdapter.__new__(HyperliquidTradeAdapter)
    adapter.info = FakeInfo()
    adapter.master_wallet_address = "0xabc"
    adapter.margin_dex = "xyz"
    adapter.leverage = 10

    assert await adapter.available_notional_usd() == 800
    assert adapter.info.calls == [("0xabc", "xyz")]


def test_agent_authorized_matches_api_wallet_case_insensitively() -> None:
    assert HyperliquidTradeAdapter._agent_authorized(
        "0xA94FEf4df319e1271Ec71d1c06fDC78AFcbea841",
        [{"address": "0xa94fef4df319e1271ec71d1c06fdc78afcbea841", "name": "lavis"}],
    )


def test_agent_authorized_rejects_missing_api_wallet() -> None:
    assert not HyperliquidTradeAdapter._agent_authorized(
        "0xa94fef4df319e1271ec71d1c06fdc78afcbea841",
        [{"address": "0x58b5154470bf5666624f2690bdeda9e5d3133fd8", "name": "ScopeFi"}],
    )


def test_round_price_uses_safe_taker_direction() -> None:
    assert HyperliquidTradeAdapter._round_price(71.753983, is_buy=True) == 71.754
    assert HyperliquidTradeAdapter._round_price(71.032884, is_buy=False) == 71.032
