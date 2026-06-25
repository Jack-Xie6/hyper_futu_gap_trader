from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from hyper_futu_gap_trader.mappings import MarketMapping


class Direction(StrEnum):
    LONG_STOCK_SHORT_HYPER = "long_stock_short_hyperliquid"
    LONG_HYPER_SHORT_STOCK = "long_hyperliquid_short_stock"


@dataclass(frozen=True)
class Quote:
    symbol: str
    bid: float
    ask: float
    provider_ts: int
    recv_ts: int

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    def valid(self) -> bool:
        return self.bid > 0 and self.ask > self.bid


@dataclass(frozen=True)
class PlannedSizing:
    stock_qty: float
    planned_stock_notional: float
    planned_hyper_notional: float
    dynamic_notional_used: bool
    dynamic_notional_reason: str


@dataclass(frozen=True)
class FutuFeeSchedule:
    commission_per_share: float = 0.0049
    commission_min: float = 0.99
    platform_per_share: float = 0.005
    platform_min: float = 1.0
    sec_fee_rate: float = 0.0000278
    taf_per_share: float = 0.000166
    taf_max: float = 8.30

    def order_fee(self, *, qty: float, price: float, is_sell: bool) -> float:
        if qty <= 0:
            raise ValueError("qty must be positive")
        if price <= 0:
            raise ValueError("price must be positive")
        commission = max(qty * self.commission_per_share, self.commission_min)
        platform = max(qty * self.platform_per_share, self.platform_min)
        regulatory = 0.0
        if is_sell:
            notional = qty * price
            regulatory = notional * self.sec_fee_rate + min(qty * self.taf_per_share, self.taf_max)
        return commission + platform + regulatory


@dataclass(frozen=True)
class CostModel:
    exit_gap: float
    slippage_per_leg_per_fill: float
    hyper_fee_per_fill: float
    futu_fee_schedule: FutuFeeSchedule = FutuFeeSchedule()
    notional_per_leg_usd: float = 1_000.0
    max_dynamic_notional_per_leg_usd: float = 2_200.0
    hyper_notional_mode: str = "MATCH_STOCK"
    hyper_margin_per_leg_usd: float | None = None
    hyper_leverage: int = 1
    stock_short_roundtrip_cost: float = 0.0

    def roundtrip_cost(
        self,
        *,
        requires_stock_short: bool,
        stock_quote: Quote,
        planned_sizing: PlannedSizing,
    ) -> float:
        leg_count = 2
        fill_count = 2
        slippage = self.slippage_per_leg_per_fill * leg_count * fill_count
        stock_fees = self.stock_roundtrip_fee_ratio(
            stock_quote=stock_quote,
            requires_stock_short=requires_stock_short,
            planned_sizing=planned_sizing,
        )
        fees = self.hyper_fee_per_fill * fill_count + stock_fees
        short_cost = self.stock_short_roundtrip_cost if requires_stock_short else 0.0
        return slippage + fees + short_cost

    def stock_roundtrip_fee_ratio(
        self,
        *,
        stock_quote: Quote,
        requires_stock_short: bool,
        planned_sizing: PlannedSizing,
    ) -> float:
        entry_price = stock_quote.bid if requires_stock_short else stock_quote.ask
        qty = planned_sizing.stock_qty
        entry_is_sell = requires_stock_short
        exit_price = stock_quote.ask if requires_stock_short else stock_quote.bid
        exit_is_sell = not requires_stock_short
        entry_fee = self.futu_fee_schedule.order_fee(
            qty=qty,
            price=entry_price,
            is_sell=entry_is_sell,
        )
        exit_fee = self.futu_fee_schedule.order_fee(
            qty=qty,
            price=exit_price,
            is_sell=exit_is_sell,
        )
        return (entry_fee + exit_fee) / planned_sizing.planned_stock_notional


@dataclass(frozen=True)
class Candidate:
    mapping: MarketMapping
    direction: Direction
    entry_gap: float
    expected_net_edge: float
    estimated_roundtrip_cost: float
    observed_ts: int
    hyper_quote: Quote
    stock_quote: Quote
    stock_qty: float
    planned_stock_notional: float
    planned_hyper_notional: float
    dynamic_notional_used: bool
    dynamic_notional_reason: str

    @property
    def requires_stock_short(self) -> bool:
        return self.direction == Direction.LONG_HYPER_SHORT_STOCK


def build_candidate(
    *,
    mapping: MarketMapping,
    hyper_quote: Quote,
    stock_quote: Quote,
    now_ms: int,
    max_quote_age_ms: int,
    cost_model: CostModel,
    min_entry_gap: float = 0.0,
    hyper_notional_cap_usd: float | None = None,
) -> Candidate | None:
    if not hyper_quote.valid() or not stock_quote.valid():
        return None
    if now_ms - hyper_quote.provider_ts < 0 or now_ms - stock_quote.provider_ts < 0:
        return None
    if now_ms - hyper_quote.provider_ts > max_quote_age_ms:
        return None
    if now_ms - stock_quote.provider_ts > max_quote_age_ms:
        return None

    avg_mid = (hyper_quote.mid + stock_quote.mid) / 2
    if avg_mid <= 0:
        return None

    direction: Direction | None = None
    entry_gap = 0.0
    if hyper_quote.bid > stock_quote.ask:
        direction = Direction.LONG_STOCK_SHORT_HYPER
        entry_gap = (hyper_quote.bid - stock_quote.ask) / avg_mid
    elif stock_quote.bid > hyper_quote.ask:
        direction = Direction.LONG_HYPER_SHORT_STOCK
        entry_gap = (stock_quote.bid - hyper_quote.ask) / avg_mid
    if direction is None:
        return None
    if entry_gap < min_entry_gap:
        return None

    requires_stock_short = direction == Direction.LONG_HYPER_SHORT_STOCK
    entry_stock_price = stock_quote.bid if requires_stock_short else stock_quote.ask
    planned_sizing = plan_sizing(
        entry_stock_price=entry_stock_price,
        base_notional=cost_model.notional_per_leg_usd,
        max_dynamic_notional=cost_model.max_dynamic_notional_per_leg_usd,
        hyper_notional_mode=cost_model.hyper_notional_mode,
        hyper_margin_per_leg_usd=cost_model.hyper_margin_per_leg_usd,
        hyper_leverage=cost_model.hyper_leverage,
        hyper_notional_cap_usd=hyper_notional_cap_usd,
    )
    if planned_sizing is None:
        return None
    try:
        roundtrip_cost = cost_model.roundtrip_cost(
            requires_stock_short=requires_stock_short,
            stock_quote=stock_quote,
            planned_sizing=planned_sizing,
        )
    except ValueError:
        return None
    expected_net_edge = entry_gap - cost_model.exit_gap - roundtrip_cost

    return Candidate(
        mapping=mapping,
        direction=direction,
        entry_gap=entry_gap,
        expected_net_edge=expected_net_edge,
        estimated_roundtrip_cost=roundtrip_cost,
        observed_ts=now_ms,
        hyper_quote=hyper_quote,
        stock_quote=stock_quote,
        stock_qty=planned_sizing.stock_qty,
        planned_stock_notional=planned_sizing.planned_stock_notional,
        planned_hyper_notional=planned_sizing.planned_hyper_notional,
        dynamic_notional_used=planned_sizing.dynamic_notional_used,
        dynamic_notional_reason=planned_sizing.dynamic_notional_reason,
    )


def plan_sizing(
    *,
    entry_stock_price: float,
    base_notional: float,
    max_dynamic_notional: float,
    hyper_notional_mode: str = "MATCH_STOCK",
    hyper_margin_per_leg_usd: float | None = None,
    hyper_leverage: int = 1,
    hyper_notional_cap_usd: float | None = None,
) -> PlannedSizing | None:
    if entry_stock_price <= 0:
        return None
    if base_notional <= 0:
        return None
    if max_dynamic_notional <= 0:
        return None
    if hyper_leverage <= 0:
        return None
    configured_hyper_notional = _planned_hyper_notional(
        base_notional,
        hyper_notional_mode=hyper_notional_mode,
        hyper_margin_per_leg_usd=hyper_margin_per_leg_usd,
        hyper_leverage=hyper_leverage,
    )
    if configured_hyper_notional is None:
        return None

    if hyper_notional_cap_usd is not None:
        if hyper_notional_cap_usd <= 0:
            return None
        capped_notional = min(configured_hyper_notional, hyper_notional_cap_usd)
        return _plan_sizing_with_aligned_cap(
            entry_stock_price=entry_stock_price,
            target_notional=capped_notional,
            max_dynamic_notional=max_dynamic_notional,
        )

    qty = math.floor(base_notional / entry_stock_price)
    if qty >= 1:
        planned_notional = qty * entry_stock_price
        hyper_notional = _planned_hyper_notional(
            planned_notional,
            hyper_notional_mode=hyper_notional_mode,
            hyper_margin_per_leg_usd=hyper_margin_per_leg_usd,
            hyper_leverage=hyper_leverage,
        )
        if hyper_notional is None:
            return None
        return PlannedSizing(
            stock_qty=float(qty),
            planned_stock_notional=planned_notional,
            planned_hyper_notional=hyper_notional,
            dynamic_notional_used=False,
            dynamic_notional_reason="base_notional_sufficient",
        )

    if entry_stock_price > max_dynamic_notional:
        return None

    hyper_notional = _planned_hyper_notional(
        entry_stock_price,
        hyper_notional_mode=hyper_notional_mode,
        hyper_margin_per_leg_usd=hyper_margin_per_leg_usd,
        hyper_leverage=hyper_leverage,
    )
    if hyper_notional is None:
        return None
    return PlannedSizing(
        stock_qty=1.0,
        planned_stock_notional=entry_stock_price,
        planned_hyper_notional=hyper_notional,
        dynamic_notional_used=True,
        dynamic_notional_reason="base_notional_below_one_share",
    )


def _plan_sizing_with_aligned_cap(
    *,
    entry_stock_price: float,
    target_notional: float,
    max_dynamic_notional: float,
) -> PlannedSizing | None:
    if target_notional <= 0:
        return None
    qty = math.floor(target_notional / entry_stock_price)
    if qty >= 1:
        planned_notional = qty * entry_stock_price
        return PlannedSizing(
            stock_qty=float(qty),
            planned_stock_notional=planned_notional,
            planned_hyper_notional=planned_notional,
            dynamic_notional_used=False,
            dynamic_notional_reason="hyper_cap_aligned",
        )
    if entry_stock_price > max_dynamic_notional or entry_stock_price > target_notional:
        return None
    return PlannedSizing(
        stock_qty=1.0,
        planned_stock_notional=entry_stock_price,
        planned_hyper_notional=entry_stock_price,
        dynamic_notional_used=True,
        dynamic_notional_reason="hyper_cap_aligned_one_share",
    )


def _planned_hyper_notional(
    stock_notional: float,
    *,
    hyper_notional_mode: str,
    hyper_margin_per_leg_usd: float | None,
    hyper_leverage: int,
) -> float | None:
    mode = hyper_notional_mode.upper()
    if mode == "MATCH_STOCK":
        return stock_notional
    if mode == "MARGIN_LEVERAGE":
        if hyper_margin_per_leg_usd is None or hyper_margin_per_leg_usd <= 0:
            return None
        return hyper_margin_per_leg_usd * hyper_leverage
    return None


def select_top_candidates(
    candidates: list[Candidate],
    *,
    max_open_pairs: int,
    blocked_hyper_symbols: set[str] | None = None,
    stock_shortable: dict[str, bool] | None = None,
) -> list[Candidate]:
    blocked = blocked_hyper_symbols or set()
    shortable = stock_shortable or {}
    filtered: list[Candidate] = []
    for candidate in candidates:
        if candidate.mapping.hyperliquid in blocked:
            continue
        if candidate.requires_stock_short and not shortable.get(candidate.mapping.eodhd_symbol, False):
            continue
        filtered.append(candidate)
    filtered.sort(
        key=lambda item: (item.entry_gap, item.expected_net_edge, item.observed_ts),
        reverse=True,
    )
    return filtered[:max_open_pairs]
