from __future__ import annotations

import pytest

from hyper_futu_gap_trader.audit import AuditLogger
from hyper_futu_gap_trader.execution import (
    ExecutionConfig,
    ExecutionEngine,
    OpenPositionError,
    OrderResult,
    estimate_position_pnl,
)
from hyper_futu_gap_trader.mappings import MarketMapping
from hyper_futu_gap_trader.strategy import CostModel, Quote, build_candidate


class FakeStockBroker:
    def __init__(
        self,
        *,
        shortable: bool = True,
        fail_buy: bool = False,
        fail_if_shortable_called: bool = False,
        fill_ratio: float = 1.0,
    ) -> None:
        self.shortable = shortable
        self.fail_buy = fail_buy
        self.fail_if_shortable_called = fail_if_shortable_called
        self.fill_ratio = fill_ratio
        self.orders: list[tuple[str, str, float]] = []
        self.limit_prices: list[float] = []
        self.is_shortable_calls = 0

    async def is_shortable(self, stock_symbol: str, qty: float, reference_price: float) -> bool:
        self.is_shortable_calls += 1
        if self.fail_if_shortable_called:
            raise AssertionError("open_position should rely on precomputed shortable cache")
        return self.shortable

    async def buy_stock(self, stock_symbol: str, qty: float, limit_price: float) -> OrderResult:
        self.orders.append(("buy", stock_symbol, qty))
        self.limit_prices.append(limit_price)
        filled_qty = 0 if self.fail_buy else qty * self.fill_ratio
        return OrderResult("futu", stock_symbol, "buy", qty, filled_qty, limit_price, "1", not self.fail_buy)

    async def sell_stock(self, stock_symbol: str, qty: float, limit_price: float) -> OrderResult:
        self.orders.append(("sell", stock_symbol, qty))
        self.limit_prices.append(limit_price)
        return OrderResult("futu", stock_symbol, "sell", qty, qty, limit_price, "2", True)

    async def short_stock(self, stock_symbol: str, qty: float, limit_price: float) -> OrderResult:
        self.orders.append(("short", stock_symbol, qty))
        self.limit_prices.append(limit_price)
        return OrderResult("futu", stock_symbol, "sell_short", qty, qty, limit_price, "3", True)


class FakeHyperBroker:
    def __init__(self, *, fail_sell: bool = False, fill_ratio: float = 1.0) -> None:
        self.fail_sell = fail_sell
        self.fill_ratio = fill_ratio
        self.orders: list[tuple[str, str, float, bool]] = []
        self.limit_prices: list[float] = []

    async def buy_hyper(self, hyper_symbol: str, qty: float, limit_price: float, *, reduce_only: bool) -> OrderResult:
        self.orders.append(("buy", hyper_symbol, qty, reduce_only))
        self.limit_prices.append(limit_price)
        return OrderResult("hyperliquid", hyper_symbol, "buy", qty, qty * self.fill_ratio, limit_price, "h1", True)

    async def sell_hyper(self, hyper_symbol: str, qty: float, limit_price: float, *, reduce_only: bool) -> OrderResult:
        self.orders.append(("sell", hyper_symbol, qty, reduce_only))
        self.limit_prices.append(limit_price)
        if self.fail_sell:
            raise RuntimeError("hyper sell failed")
        return OrderResult("hyperliquid", hyper_symbol, "sell", qty, qty * self.fill_ratio, limit_price, "h2", True)


def candidate():
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    result = build_candidate(
        mapping=mapping,
        hyper_quote=Quote("xyz:AAA", 105, 105.1, 10_000, 10_000),
        stock_quote=Quote("AAA", 100, 100.1, 10_000, 10_000),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=CostModel(0.003, 0.0001, 0.0001),
    )
    assert result is not None
    return result


def short_stock_candidate():
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    result = build_candidate(
        mapping=mapping,
        hyper_quote=Quote("xyz:AAA", 100, 100.1, 10_000, 10_000),
        stock_quote=Quote("AAA", 105, 105.1, 10_000, 10_000),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=CostModel(0.003, 0.0001, 0.0001),
        min_entry_gap=0.01,
    )
    assert result is not None
    assert result.requires_stock_short
    return result


def high_price_candidate():
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    result = build_candidate(
        mapping=mapping,
        hyper_quote=Quote("xyz:AAA", 1_600, 1_601, 10_000, 10_000),
        stock_quote=Quote("AAA", 1_500, 1_501, 10_000, 10_000),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=CostModel(0.003, 0.0001, 0.0001),
        min_entry_gap=0.01,
    )
    assert result is not None
    return result


def near_threshold_candidate():
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    result = build_candidate(
        mapping=mapping,
        hyper_quote=Quote("xyz:AAA", 101.36, 101.46, 10_000, 10_000),
        stock_quote=Quote("AAA", 100.0, 100.1, 10_000, 10_000),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=CostModel(0.003, 0.0001, 0.0001),
        min_entry_gap=0.012,
    )
    assert result is not None
    return result


@pytest.mark.asyncio
async def test_open_position_submits_two_live_legs(tmp_path) -> None:
    stock = FakeStockBroker()
    hyper = FakeHyperBroker()
    engine = ExecutionEngine(
        stock_broker=stock,
        hyper_broker=hyper,
        config=ExecutionConfig(notional_per_leg_usd=1000, slippage_per_leg_per_fill=0.005),
        audit=AuditLogger(tmp_path),
    )

    position = await engine.open_position(candidate())

    assert position.stock_qty > 0
    assert position.hyper_qty > 0
    assert stock.orders[0][0] == "buy"
    assert hyper.orders[0][0] == "sell"


@pytest.mark.asyncio
async def test_open_position_uses_dynamic_one_share_sizing(tmp_path) -> None:
    stock = FakeStockBroker()
    hyper = FakeHyperBroker()
    engine = ExecutionEngine(
        stock_broker=stock,
        hyper_broker=hyper,
        config=ExecutionConfig(notional_per_leg_usd=1000, slippage_per_leg_per_fill=0.005),
        audit=AuditLogger(tmp_path),
    )
    opened = high_price_candidate()

    position = await engine.open_position(opened)

    assert position.stock_qty == 1
    assert stock.orders[0] == ("buy", "AAA", 1)
    assert hyper.orders[0][0] == "sell"
    assert hyper.orders[0][2] == pytest.approx(opened.planned_hyper_notional / 1_600)


@pytest.mark.asyncio
async def test_open_position_uses_sweep_to_target_taker_limits(tmp_path) -> None:
    stock = FakeStockBroker()
    hyper = FakeHyperBroker()
    engine = ExecutionEngine(
        stock_broker=stock,
        hyper_broker=hyper,
        config=ExecutionConfig(
            notional_per_leg_usd=1000,
            slippage_per_leg_per_fill=0.005,
            entry_taker_target_gap=0.012,
        ),
        audit=AuditLogger(tmp_path),
    )
    opened = candidate()

    await engine.open_position(opened)

    assert stock.limit_prices[0] > opened.stock_quote.ask * 1.005
    assert hyper.limit_prices[0] < opened.hyper_quote.bid * 0.995


@pytest.mark.asyncio
async def test_open_position_caps_entry_taker_slippage_near_threshold(tmp_path) -> None:
    stock = FakeStockBroker()
    hyper = FakeHyperBroker()
    engine = ExecutionEngine(
        stock_broker=stock,
        hyper_broker=hyper,
        config=ExecutionConfig(
            notional_per_leg_usd=1000,
            slippage_per_leg_per_fill=0.005,
            entry_taker_target_gap=0.012,
            entry_taker_slippage_per_leg=0.01,
        ),
        audit=AuditLogger(tmp_path),
    )
    opened = near_threshold_candidate()

    await engine.open_position(opened)

    mid = (opened.hyper_quote.mid + opened.stock_quote.mid) / 2
    budget = (opened.entry_gap - 0.012) * mid / 2

    assert stock.limit_prices[0] == pytest.approx(opened.stock_quote.ask + budget)
    assert hyper.limit_prices[0] == pytest.approx(opened.hyper_quote.bid - budget)


@pytest.mark.asyncio
async def test_open_position_accepts_small_partial_notional_imbalance(tmp_path) -> None:
    stock = FakeStockBroker(fill_ratio=0.96)
    hyper = FakeHyperBroker(fill_ratio=1.0)
    engine = ExecutionEngine(
        stock_broker=stock,
        hyper_broker=hyper,
        config=ExecutionConfig(
            notional_per_leg_usd=1000,
            slippage_per_leg_per_fill=0.005,
            max_open_notional_imbalance_ratio=0.10,
        ),
        audit=AuditLogger(tmp_path),
    )

    position = await engine.open_position(candidate())

    assert position.stock_qty < position.stock_entry.requested_qty
    assert position.hyper_qty == pytest.approx(position.hyper_entry.requested_qty)


@pytest.mark.asyncio
async def test_open_position_unwinds_large_partial_notional_imbalance(tmp_path) -> None:
    stock = FakeStockBroker(fill_ratio=0.50)
    hyper = FakeHyperBroker(fill_ratio=1.0)
    engine = ExecutionEngine(
        stock_broker=stock,
        hyper_broker=hyper,
        config=ExecutionConfig(
            notional_per_leg_usd=1000,
            slippage_per_leg_per_fill=0.005,
            max_open_notional_imbalance_ratio=0.10,
        ),
        audit=AuditLogger(tmp_path),
    )

    with pytest.raises(OpenPositionError) as exc_info:
        await engine.open_position(candidate())

    assert exc_info.value.unwind_pnl_usd is not None
    assert any(order[0] == "sell" for order in stock.orders)
    assert any(order[0] == "buy" and order[3] for order in hyper.orders)


@pytest.mark.asyncio
async def test_open_position_short_stock_does_not_query_shortable(tmp_path) -> None:
    stock = FakeStockBroker(fail_if_shortable_called=True)
    hyper = FakeHyperBroker()
    engine = ExecutionEngine(
        stock_broker=stock,
        hyper_broker=hyper,
        config=ExecutionConfig(notional_per_leg_usd=1000, slippage_per_leg_per_fill=0.005),
        audit=AuditLogger(tmp_path),
    )

    position = await engine.open_position(short_stock_candidate())

    assert position.stock_qty > 0
    assert stock.is_shortable_calls == 0
    assert stock.orders[0][0] == "short"
    assert hyper.orders[0][0] == "buy"


@pytest.mark.asyncio
async def test_open_position_unwinds_when_one_leg_fails(tmp_path) -> None:
    stock = FakeStockBroker(fail_buy=True)
    hyper = FakeHyperBroker()
    engine = ExecutionEngine(
        stock_broker=stock,
        hyper_broker=hyper,
        config=ExecutionConfig(notional_per_leg_usd=1000, slippage_per_leg_per_fill=0.005),
        audit=AuditLogger(tmp_path),
    )

    with pytest.raises(RuntimeError):
        await engine.open_position(candidate())

    assert any(order[0] == "buy" and order[3] for order in hyper.orders)


@pytest.mark.asyncio
async def test_open_position_unwinds_stock_when_hyper_order_raises(tmp_path) -> None:
    stock = FakeStockBroker()
    hyper = FakeHyperBroker(fail_sell=True)
    engine = ExecutionEngine(
        stock_broker=stock,
        hyper_broker=hyper,
        config=ExecutionConfig(notional_per_leg_usd=1000, slippage_per_leg_per_fill=0.005),
        audit=AuditLogger(tmp_path),
    )

    with pytest.raises(RuntimeError):
        await engine.open_position(candidate())

    assert stock.orders[0][0] == "buy"
    assert any(order[0] == "sell" for order in stock.orders)


def test_estimate_position_pnl_long_stock_short_hyper() -> None:
    opened = candidate()
    stock_entry = OrderResult("futu", "AAA.US", "buy", 10, 10, 100, "s1", True)
    hyper_entry = OrderResult("hyper", "xyz:AAA", "sell", 10, 10, 105, "h1", True)
    stock_close = OrderResult("futu", "AAA.US", "sell", 10, 10, 102, "s2", True)
    hyper_close = OrderResult("hyper", "xyz:AAA", "buy", 10, 10, 103, "h2", True)

    pnl = estimate_position_pnl(opened.direction, stock_entry, hyper_entry, stock_close, hyper_close)

    assert pnl == 40
