from __future__ import annotations

import pytest

from hyper_futu_gap_trader.mappings import MarketMapping
from hyper_futu_gap_trader.strategy import (
    CostModel,
    Direction,
    Quote,
    build_candidate,
    plan_sizing,
    select_top_candidates,
)


def quote(symbol: str, bid: float, ask: float, ts: int = 10_000) -> Quote:
    return Quote(symbol=symbol, bid=bid, ask=ask, provider_ts=ts, recv_ts=ts)


def low_cost() -> CostModel:
    return CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.0001,
        hyper_fee_per_fill=0.0001,
    )


def test_build_candidate_hyper_high_long_stock_short_hyper() -> None:
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    candidate = build_candidate(
        mapping=mapping,
        hyper_quote=quote("xyz:AAA", 105, 105.1),
        stock_quote=quote("AAA", 100, 100.1),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=low_cost(),
    )

    assert candidate is not None
    assert candidate.direction == Direction.LONG_STOCK_SHORT_HYPER
    assert candidate.expected_net_edge > 0
    assert candidate.stock_qty == 9
    assert candidate.planned_stock_notional == pytest.approx(900.9)
    assert not candidate.dynamic_notional_used


def test_build_candidate_stock_high_requires_stock_short() -> None:
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    candidate = build_candidate(
        mapping=mapping,
        hyper_quote=quote("xyz:AAA", 100, 100.1),
        stock_quote=quote("AAA", 105, 105.1),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=low_cost(),
    )

    assert candidate is not None
    assert candidate.direction == Direction.LONG_HYPER_SHORT_STOCK
    assert candidate.requires_stock_short


def test_candidate_kept_when_raw_gap_passes_even_if_cost_eats_edge() -> None:
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    candidate = build_candidate(
        mapping=mapping,
        hyper_quote=quote("xyz:AAA", 102.00, 102.01),
        stock_quote=quote("AAA", 100.00, 100.01),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=CostModel(
            exit_gap=0.003,
            slippage_per_leg_per_fill=0.005,
            hyper_fee_per_fill=0.0005,
        ),
        min_entry_gap=0.01,
    )

    assert candidate is not None
    assert candidate.entry_gap >= 0.01
    assert candidate.expected_net_edge < 0


def test_candidate_rejected_below_min_entry_gap() -> None:
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    candidate = build_candidate(
        mapping=mapping,
        hyper_quote=quote("xyz:AAA", 100.50, 100.51),
        stock_quote=quote("AAA", 100.00, 100.01),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=low_cost(),
        min_entry_gap=0.01,
    )

    assert candidate is None


def test_select_top_candidates_skips_unshortable_stock() -> None:
    mapping_a = MarketMapping("xyz:A", "A.US")
    mapping_b = MarketMapping("xyz:B", "B.US")
    candidate_a = build_candidate(
        mapping=mapping_a,
        hyper_quote=quote("xyz:A", 100, 100.1),
        stock_quote=quote("A", 110, 110.1),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=low_cost(),
    )
    candidate_b = build_candidate(
        mapping=mapping_b,
        hyper_quote=quote("xyz:B", 110, 110.1),
        stock_quote=quote("B", 100, 100.1),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=low_cost(),
    )

    selected = select_top_candidates(
        [candidate_a, candidate_b],  # type: ignore[list-item]
        max_open_pairs=3,
        stock_shortable={"A": False},
    )

    assert selected == [candidate_b]


def test_select_top_candidates_ranks_by_raw_entry_gap_before_net_edge() -> None:
    mapping_a = MarketMapping("xyz:A", "A.US")
    mapping_b = MarketMapping("xyz:B", "B.US")
    candidate_a = build_candidate(
        mapping=mapping_a,
        hyper_quote=quote("xyz:A", 104, 104.1),
        stock_quote=quote("A", 100, 100.1),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=CostModel(
            exit_gap=0.003,
            slippage_per_leg_per_fill=0.005,
            hyper_fee_per_fill=0.0005,
        ),
        min_entry_gap=0.01,
    )
    candidate_b = build_candidate(
        mapping=mapping_b,
        hyper_quote=quote("xyz:B", 102, 102.1),
        stock_quote=quote("B", 100, 100.1),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=low_cost(),
        min_entry_gap=0.01,
    )
    assert candidate_a is not None
    assert candidate_b is not None
    assert candidate_a.expected_net_edge < candidate_b.expected_net_edge

    selected = select_top_candidates([candidate_b, candidate_a], max_open_pairs=1)

    assert selected == [candidate_a]


def test_plan_sizing_uses_base_notional_when_it_buys_at_least_one_share() -> None:
    sizing = plan_sizing(
        entry_stock_price=400,
        base_notional=1_000,
        max_dynamic_notional=2_200,
    )

    assert sizing is not None
    assert sizing.stock_qty == 2
    assert sizing.planned_stock_notional == 800
    assert sizing.planned_hyper_notional == 800
    assert not sizing.dynamic_notional_used


def test_plan_sizing_dynamic_one_share_when_base_notional_is_too_small() -> None:
    sizing = plan_sizing(
        entry_stock_price=1_500,
        base_notional=1_000,
        max_dynamic_notional=2_200,
    )

    assert sizing is not None
    assert sizing.stock_qty == 1
    assert sizing.planned_stock_notional == 1_500
    assert sizing.planned_hyper_notional == 1_500
    assert sizing.dynamic_notional_used


def test_plan_sizing_can_use_margin_times_leverage_for_hyper_notional() -> None:
    sizing = plan_sizing(
        entry_stock_price=400,
        base_notional=1_000,
        max_dynamic_notional=2_200,
        hyper_notional_mode="MARGIN_LEVERAGE",
        hyper_margin_per_leg_usd=200,
        hyper_leverage=5,
    )

    assert sizing is not None
    assert sizing.planned_stock_notional == 800
    assert sizing.planned_hyper_notional == 1_000


def test_plan_sizing_aligns_stock_and_hyper_when_cap_is_present() -> None:
    sizing = plan_sizing(
        entry_stock_price=100,
        base_notional=1_000,
        max_dynamic_notional=2_200,
        hyper_notional_mode="MARGIN_LEVERAGE",
        hyper_margin_per_leg_usd=200,
        hyper_leverage=5,
        hyper_notional_cap_usd=350,
    )

    assert sizing is not None
    assert sizing.stock_qty == 3
    assert sizing.planned_stock_notional == 300
    assert sizing.planned_hyper_notional == 300
    assert sizing.dynamic_notional_reason == "hyper_cap_aligned"


def test_plan_sizing_rejects_when_hyper_cap_cannot_cover_one_share() -> None:
    sizing = plan_sizing(
        entry_stock_price=100,
        base_notional=1_000,
        max_dynamic_notional=2_200,
        hyper_notional_cap_usd=99,
    )

    assert sizing is None


def test_plan_sizing_rejects_margin_leverage_without_margin_amount() -> None:
    sizing = plan_sizing(
        entry_stock_price=400,
        base_notional=1_000,
        max_dynamic_notional=2_200,
        hyper_notional_mode="MARGIN_LEVERAGE",
        hyper_margin_per_leg_usd=None,
        hyper_leverage=5,
    )

    assert sizing is None


def test_plan_sizing_rejects_stock_above_dynamic_notional_cap() -> None:
    sizing = plan_sizing(
        entry_stock_price=2_201,
        base_notional=1_000,
        max_dynamic_notional=2_200,
    )

    assert sizing is None


def test_build_candidate_uses_dynamic_one_share_sizing() -> None:
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    candidate = build_candidate(
        mapping=mapping,
        hyper_quote=quote("xyz:AAA", 1_600, 1_601),
        stock_quote=quote("AAA", 1_500, 1_501),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=low_cost(),
        min_entry_gap=0.01,
    )

    assert candidate is not None
    assert candidate.stock_qty == 1
    assert candidate.planned_stock_notional == 1_501
    assert candidate.planned_hyper_notional == 1_501
    assert candidate.dynamic_notional_used


def test_build_candidate_uses_margin_leverage_hyper_notional() -> None:
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    candidate = build_candidate(
        mapping=mapping,
        hyper_quote=quote("xyz:AAA", 450, 451),
        stock_quote=quote("AAA", 400, 401),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=CostModel(
            exit_gap=0.003,
            slippage_per_leg_per_fill=0.0001,
            hyper_fee_per_fill=0.0005,
            hyper_notional_mode="MARGIN_LEVERAGE",
            hyper_margin_per_leg_usd=200,
            hyper_leverage=5,
        ),
        min_entry_gap=0.01,
    )

    assert candidate is not None
    assert candidate.planned_stock_notional == 802
    assert candidate.planned_hyper_notional == 1_000


def test_build_candidate_rejects_stock_above_dynamic_notional_cap() -> None:
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    candidate = build_candidate(
        mapping=mapping,
        hyper_quote=quote("xyz:AAA", 2_400, 2_401),
        stock_quote=quote("AAA", 2_250, 2_251),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=low_cost(),
        min_entry_gap=0.01,
    )

    assert candidate is None
