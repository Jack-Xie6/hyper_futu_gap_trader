from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from hyper_futu_gap_trader.audit import AuditLogger
from hyper_futu_gap_trader.strategy import Candidate, Direction, Quote


class PositionStatus(StrEnum):
    PENDING_OPEN = "pending_open"
    OPEN = "open"
    PENDING_CLOSE = "pending_close"
    CLOSED = "closed"
    FAILED_HEDGED = "failed_hedged"


@dataclass(frozen=True)
class OrderResult:
    venue: str
    symbol: str
    side: str
    requested_qty: float
    filled_qty: float
    avg_price: float
    order_id: str | None
    success: bool
    message: str = ""

    @property
    def fully_filled(self) -> bool:
        return self.success and self.filled_qty >= self.requested_qty * 0.999


@dataclass
class LivePosition:
    candidate: Candidate
    status: PositionStatus
    stock_qty: float
    hyper_qty: float
    stock_entry: OrderResult
    hyper_entry: OrderResult


@dataclass(frozen=True)
class CloseResult:
    stock_order: OrderResult
    hyper_order: OrderResult


class OpenPositionError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        stock_result: OrderResult,
        hyper_result: OrderResult,
        unwind_result: CloseResult | None = None,
        unwind_pnl_usd: float | None = None,
    ) -> None:
        super().__init__(message)
        self.stock_result = stock_result
        self.hyper_result = hyper_result
        self.unwind_result = unwind_result
        self.unwind_pnl_usd = unwind_pnl_usd

    @property
    def has_filled_exposure(self) -> bool:
        return self.stock_result.filled_qty > 0 or self.hyper_result.filled_qty > 0


class ClosePositionError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        stock_result: OrderResult,
        hyper_result: OrderResult,
    ) -> None:
        super().__init__(message)
        self.stock_result = stock_result
        self.hyper_result = hyper_result


class StockBroker(Protocol):
    async def is_shortable(self, stock_symbol: str, qty: float, reference_price: float) -> bool: ...
    async def buy_stock(self, stock_symbol: str, qty: float, limit_price: float) -> OrderResult: ...
    async def sell_stock(self, stock_symbol: str, qty: float, limit_price: float) -> OrderResult: ...
    async def short_stock(self, stock_symbol: str, qty: float, limit_price: float) -> OrderResult: ...


class HyperBroker(Protocol):
    async def available_notional_usd(self) -> float | None: ...
    async def buy_hyper(
        self, hyper_symbol: str, qty: float, limit_price: float, *, reduce_only: bool
    ) -> OrderResult: ...
    async def sell_hyper(
        self, hyper_symbol: str, qty: float, limit_price: float, *, reduce_only: bool
    ) -> OrderResult: ...


@dataclass(frozen=True)
class ExecutionConfig:
    notional_per_leg_usd: float
    slippage_per_leg_per_fill: float
    entry_taker_target_gap: float = 0.012
    entry_taker_slippage_per_leg: float = 0.01
    max_open_notional_imbalance_ratio: float = 0.20


class ExecutionEngine:
    def __init__(
        self,
        *,
        stock_broker: StockBroker,
        hyper_broker: HyperBroker,
        config: ExecutionConfig,
        audit: AuditLogger,
    ) -> CloseResult:
        self.stock_broker = stock_broker
        self.hyper_broker = hyper_broker
        self.config = config
        self.audit = audit

    async def open_position(self, candidate: Candidate) -> LivePosition:
        stock_symbol = candidate.mapping.eodhd_symbol
        hyper_symbol = candidate.mapping.hyperliquid
        stock_qty = candidate.stock_qty
        stock_limit_price, hyper_limit_price = self._entry_taker_limit_prices(candidate)
        if candidate.direction == Direction.LONG_STOCK_SHORT_HYPER:
            hyper_qty = self._qty(candidate.hyper_quote.bid, notional=candidate.planned_hyper_notional)
            stock_side = "buy"
            hyper_side = "sell"
            stock_order = self.stock_broker.buy_stock(
                stock_symbol,
                stock_qty,
                limit_price=stock_limit_price,
            )
            hyper_order = self.hyper_broker.sell_hyper(
                hyper_symbol,
                hyper_qty,
                limit_price=hyper_limit_price,
                reduce_only=False,
            )
        else:
            hyper_qty = self._qty(candidate.hyper_quote.ask, notional=candidate.planned_hyper_notional)
            stock_side = "sell_short"
            hyper_side = "buy"
            stock_order = self.stock_broker.short_stock(
                stock_symbol,
                stock_qty,
                limit_price=stock_limit_price,
            )
            hyper_order = self.hyper_broker.buy_hyper(
                hyper_symbol,
                hyper_qty,
                limit_price=hyper_limit_price,
                reduce_only=False,
            )

        self.audit.write(
            "open_orders_submitted",
            hyper_symbol=hyper_symbol,
            stock_symbol=stock_symbol,
            direction=candidate.direction,
            expected_net_edge=candidate.expected_net_edge,
            stock_qty=candidate.stock_qty,
            planned_stock_notional=candidate.planned_stock_notional,
            planned_hyper_notional=candidate.planned_hyper_notional,
            dynamic_notional_used=candidate.dynamic_notional_used,
            dynamic_notional_reason=candidate.dynamic_notional_reason,
            taker_target_gap=self.config.entry_taker_target_gap,
            entry_taker_slippage_per_leg=self.config.entry_taker_slippage_per_leg,
            stock_limit_price=stock_limit_price,
            hyper_limit_price=hyper_limit_price,
        )
        (stock_raw, stock_elapsed), (hyper_raw, hyper_elapsed) = await asyncio.gather(
            _measure_order(stock_order),
            _measure_order(hyper_order),
        )
        stock_result = _coerce_order_result(
            stock_raw,
            venue="futu",
            symbol=stock_symbol,
            side=stock_side,
            requested_qty=stock_qty,
        )
        hyper_result = _coerce_order_result(
            hyper_raw,
            venue="hyperliquid",
            symbol=hyper_symbol,
            side=hyper_side,
            requested_qty=hyper_qty,
        )
        acceptable, imbalance_ratio = self._open_results_acceptable(stock_result, hyper_result)
        if acceptable:
            fully_filled = stock_result.fully_filled and hyper_result.fully_filled
            self.audit.write(
                "position_opened",
                hyper_symbol=hyper_symbol,
                stock_symbol=stock_symbol,
                fully_filled=fully_filled,
                stock_order=stock_result.__dict__,
                hyper_order=hyper_result.__dict__,
                stock_elapsed_seconds=stock_elapsed,
                hyper_elapsed_seconds=hyper_elapsed,
                notional_imbalance_ratio=imbalance_ratio,
                max_open_notional_imbalance_ratio=self.config.max_open_notional_imbalance_ratio,
            )
            return LivePosition(
                candidate=candidate,
                status=PositionStatus.OPEN,
                stock_qty=stock_result.filled_qty,
                hyper_qty=hyper_result.filled_qty,
                stock_entry=stock_result,
                hyper_entry=hyper_result,
            )

        unwind_result = None
        unwind_pnl_usd = None
        if stock_result.filled_qty > 0 or hyper_result.filled_qty > 0:
            unwind_result = await self._emergency_unwind(candidate, stock_result, hyper_result)
            if unwind_result is not None:
                unwind_pnl_usd = estimate_position_pnl(
                    candidate.direction,
                    stock_result,
                    hyper_result,
                    unwind_result.stock_order,
                    unwind_result.hyper_order,
                )
        raise OpenPositionError(
            f"open failed or partially filled: stock={stock_result}, hyper={hyper_result}",
            stock_result=stock_result,
            hyper_result=hyper_result,
            unwind_result=unwind_result,
            unwind_pnl_usd=unwind_pnl_usd,
        )

    async def close_position(
        self,
        position: LivePosition,
        *,
        latest_stock: Quote,
        latest_hyper: Quote,
    ) -> None:
        position.status = PositionStatus.PENDING_CLOSE
        stock_qty = position.stock_qty
        hyper_qty = position.hyper_qty
        if position.candidate.direction == Direction.LONG_STOCK_SHORT_HYPER:
            stock_result_fallback = _zero_order_result(
                venue="futu",
                symbol=position.candidate.mapping.eodhd_symbol,
                side="sell",
            )
            hyper_result_fallback = _zero_order_result(
                venue="hyperliquid",
                symbol=position.candidate.mapping.hyperliquid,
                side="buy",
            )
            stock_order = (
                self.stock_broker.sell_stock(
                    position.candidate.mapping.eodhd_symbol,
                    stock_qty,
                    limit_price=latest_stock.bid * (1 - self.config.slippage_per_leg_per_fill),
                )
                if stock_qty > 0
                else stock_result_fallback
            )
            hyper_order = (
                self.hyper_broker.buy_hyper(
                    position.candidate.mapping.hyperliquid,
                    hyper_qty,
                    limit_price=latest_hyper.ask * (1 + self.config.slippage_per_leg_per_fill),
                    reduce_only=True,
                )
                if hyper_qty > 0
                else hyper_result_fallback
            )
            stock_side = "sell"
            hyper_side = "buy"
        else:
            stock_result_fallback = _zero_order_result(
                venue="futu",
                symbol=position.candidate.mapping.eodhd_symbol,
                side="buy",
            )
            hyper_result_fallback = _zero_order_result(
                venue="hyperliquid",
                symbol=position.candidate.mapping.hyperliquid,
                side="sell",
            )
            stock_order = (
                self.stock_broker.buy_stock(
                    position.candidate.mapping.eodhd_symbol,
                    stock_qty,
                    limit_price=latest_stock.ask * (1 + self.config.slippage_per_leg_per_fill),
                )
                if stock_qty > 0
                else stock_result_fallback
            )
            hyper_order = (
                self.hyper_broker.sell_hyper(
                    position.candidate.mapping.hyperliquid,
                    hyper_qty,
                    limit_price=latest_hyper.bid * (1 - self.config.slippage_per_leg_per_fill),
                    reduce_only=True,
                )
                if hyper_qty > 0
                else hyper_result_fallback
            )
            stock_side = "buy"
            hyper_side = "sell"
        (stock_raw, stock_elapsed), (hyper_raw, hyper_elapsed) = await asyncio.gather(
            _measure_order(_resolve_order(stock_order)),
            _measure_order(_resolve_order(hyper_order)),
        )
        stock_result = _coerce_order_result(
            stock_raw,
            venue="futu",
            symbol=position.candidate.mapping.eodhd_symbol,
            side=stock_side,
            requested_qty=stock_qty,
        )
        hyper_result = _coerce_order_result(
            hyper_raw,
            venue="hyperliquid",
            symbol=position.candidate.mapping.hyperliquid,
            side=hyper_side,
            requested_qty=hyper_qty,
        )
        position.stock_qty = max(position.stock_qty - stock_result.filled_qty, 0.0)
        position.hyper_qty = max(position.hyper_qty - hyper_result.filled_qty, 0.0)
        if not stock_result.fully_filled or not hyper_result.fully_filled:
            self.audit.write(
                "close_incomplete",
                stock_order=stock_result.__dict__,
                hyper_order=hyper_result.__dict__,
                stock_elapsed_seconds=stock_elapsed,
                hyper_elapsed_seconds=hyper_elapsed,
                remaining_stock_qty=position.stock_qty,
                remaining_hyper_qty=position.hyper_qty,
            )
            raise ClosePositionError(
                "close orders did not fully fill",
                stock_result=stock_result,
                hyper_result=hyper_result,
            )
        position.status = PositionStatus.CLOSED
        self.audit.write(
            "position_closed",
            stock_order=stock_result.__dict__,
            hyper_order=hyper_result.__dict__,
            stock_elapsed_seconds=stock_elapsed,
            hyper_elapsed_seconds=hyper_elapsed,
        )
        return CloseResult(stock_order=stock_result, hyper_order=hyper_result)

    async def _emergency_unwind(
        self,
        candidate: Candidate,
        stock_result: OrderResult,
        hyper_result: OrderResult,
    ) -> CloseResult | None:
        self.audit.write(
            "emergency_unwind_started",
            stock_order=stock_result.__dict__,
            hyper_order=hyper_result.__dict__,
        )
        tasks = []
        stock_side = ""
        hyper_side = ""
        if stock_result.filled_qty > 0:
            if candidate.direction == Direction.LONG_STOCK_SHORT_HYPER:
                stock_side = "sell"
                tasks.append(
                    (
                        "stock",
                        self.stock_broker.sell_stock(
                            candidate.mapping.eodhd_symbol,
                            stock_result.filled_qty,
                            limit_price=max(stock_result.avg_price * 0.98, 0.01),
                        ),
                    )
                )
            else:
                stock_side = "buy"
                tasks.append(
                    (
                        "stock",
                        self.stock_broker.buy_stock(
                            candidate.mapping.eodhd_symbol,
                            stock_result.filled_qty,
                            limit_price=stock_result.avg_price * 1.02,
                        ),
                    )
                )
        if hyper_result.filled_qty > 0:
            if candidate.direction == Direction.LONG_STOCK_SHORT_HYPER:
                hyper_side = "buy"
                tasks.append(
                    (
                        "hyper",
                        self.hyper_broker.buy_hyper(
                            candidate.mapping.hyperliquid,
                            hyper_result.filled_qty,
                            limit_price=hyper_result.avg_price * 1.02,
                            reduce_only=True,
                        ),
                    )
                )
            else:
                hyper_side = "sell"
                tasks.append(
                    (
                        "hyper",
                        self.hyper_broker.sell_hyper(
                            candidate.mapping.hyperliquid,
                            hyper_result.filled_qty,
                            limit_price=max(hyper_result.avg_price * 0.98, 0.01),
                            reduce_only=True,
                        ),
                    )
                )
        if not tasks:
            return None
        raw_results = await asyncio.gather(*(task for _, task in tasks), return_exceptions=True)
        stock_unwind = _zero_order_result(
            venue="futu",
            symbol=candidate.mapping.eodhd_symbol,
            side=stock_side or "none",
        )
        hyper_unwind = _zero_order_result(
            venue="hyperliquid",
            symbol=candidate.mapping.hyperliquid,
            side=hyper_side or "none",
        )
        for (venue_key, _), raw in zip(tasks, raw_results, strict=True):
            if venue_key == "stock":
                stock_unwind = _coerce_order_result(
                    raw,
                    venue="futu",
                    symbol=candidate.mapping.eodhd_symbol,
                    side=stock_side,
                    requested_qty=stock_result.filled_qty,
                )
            else:
                hyper_unwind = _coerce_order_result(
                    raw,
                    venue="hyperliquid",
                    symbol=candidate.mapping.hyperliquid,
                    side=hyper_side,
                    requested_qty=hyper_result.filled_qty,
                )
        gross_pnl_usd = estimate_position_pnl(
            candidate.direction,
            stock_result,
            hyper_result,
            stock_unwind,
            hyper_unwind,
        )
        self.audit.write(
            "emergency_unwind_finished",
            stock_order=stock_unwind.__dict__,
            hyper_order=hyper_unwind.__dict__,
            gross_pnl_usd=gross_pnl_usd,
        )
        return CloseResult(stock_order=stock_unwind, hyper_order=hyper_unwind)

    def _qty(self, price: float, *, notional: float | None = None) -> float:
        if price <= 0:
            raise ValueError("price must be positive")
        return (self.config.notional_per_leg_usd if notional is None else notional) / price

    def _open_results_acceptable(
        self,
        stock_result: OrderResult,
        hyper_result: OrderResult,
    ) -> tuple[bool, float | None]:
        if stock_result.fully_filled and hyper_result.fully_filled:
            return True, _notional_imbalance_ratio(stock_result, hyper_result)
        if stock_result.filled_qty <= 0 or hyper_result.filled_qty <= 0:
            return False, _notional_imbalance_ratio(stock_result, hyper_result)
        imbalance_ratio = _notional_imbalance_ratio(stock_result, hyper_result)
        if imbalance_ratio is None:
            return False, None
        return imbalance_ratio <= self.config.max_open_notional_imbalance_ratio, imbalance_ratio

    def _entry_taker_limit_prices(self, candidate: Candidate) -> tuple[float, float]:
        mid = (candidate.hyper_quote.mid + candidate.stock_quote.mid) / 2
        gap_to_sweep = max(candidate.entry_gap - self.config.entry_taker_target_gap, 0.0)
        per_leg_price_budget = gap_to_sweep * mid / 2
        if candidate.direction == Direction.LONG_STOCK_SHORT_HYPER:
            stock_budget = min(
                candidate.stock_quote.ask * self.config.entry_taker_slippage_per_leg,
                per_leg_price_budget,
            )
            hyper_budget = min(
                candidate.hyper_quote.bid * self.config.entry_taker_slippage_per_leg,
                per_leg_price_budget,
            )
            stock_limit = candidate.stock_quote.ask + stock_budget
            hyper_limit = candidate.hyper_quote.bid - hyper_budget
        else:
            stock_budget = min(
                candidate.stock_quote.bid * self.config.entry_taker_slippage_per_leg,
                per_leg_price_budget,
            )
            hyper_budget = min(
                candidate.hyper_quote.ask * self.config.entry_taker_slippage_per_leg,
                per_leg_price_budget,
            )
            stock_limit = candidate.stock_quote.bid - stock_budget
            hyper_limit = candidate.hyper_quote.ask + hyper_budget
        return max(stock_limit, 0.01), max(hyper_limit, 0.01)


async def _resolve_order(value):
    if inspect.isawaitable(value):
        return await value
    return value


async def _measure_order(awaitable) -> tuple[OrderResult | BaseException, float]:
    started_at = time.perf_counter()
    try:
        result = await awaitable
    except BaseException as exc:
        return exc, time.perf_counter() - started_at
    return result, time.perf_counter() - started_at


def _coerce_order_result(
    value: OrderResult | BaseException,
    *,
    venue: str,
    symbol: str,
    side: str,
    requested_qty: float,
) -> OrderResult:
    if isinstance(value, OrderResult):
        return value
    return OrderResult(
        venue=venue,
        symbol=symbol,
        side=side,
        requested_qty=requested_qty,
        filled_qty=0.0,
        avg_price=0.0,
        order_id=None,
        success=False,
        message=f"{type(value).__name__}: {value}",
    )


def _zero_order_result(*, venue: str, symbol: str, side: str) -> OrderResult:
    return OrderResult(
        venue=venue,
        symbol=symbol,
        side=side,
        requested_qty=0.0,
        filled_qty=0.0,
        avg_price=0.0,
        order_id=None,
        success=True,
        message="no remaining quantity",
    )


def _notional_imbalance_ratio(
    stock_result: OrderResult,
    hyper_result: OrderResult,
) -> float | None:
    stock_notional = stock_result.filled_qty * stock_result.avg_price
    hyper_notional = hyper_result.filled_qty * hyper_result.avg_price
    largest = max(stock_notional, hyper_notional)
    if largest <= 0:
        return None
    return abs(stock_notional - hyper_notional) / largest


def estimate_position_pnl(
    direction: Direction,
    stock_entry: OrderResult,
    hyper_entry: OrderResult,
    stock_close: OrderResult,
    hyper_close: OrderResult,
) -> float:
    if direction == Direction.LONG_STOCK_SHORT_HYPER:
        stock_pnl = (stock_close.avg_price - stock_entry.avg_price) * stock_close.filled_qty
        hyper_pnl = (hyper_entry.avg_price - hyper_close.avg_price) * hyper_close.filled_qty
        return stock_pnl + hyper_pnl
    stock_pnl = (stock_entry.avg_price - stock_close.avg_price) * stock_close.filled_qty
    hyper_pnl = (hyper_close.avg_price - hyper_entry.avg_price) * hyper_close.filled_qty
    return stock_pnl + hyper_pnl
