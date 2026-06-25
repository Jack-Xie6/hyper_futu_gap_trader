from __future__ import annotations

import pytest

from hyper_futu_gap_trader.strategy import CostModel, FutuFeeSchedule, Quote, plan_sizing


def test_futu_fee_schedule_uses_minimums_for_small_high_price_order() -> None:
    schedule = FutuFeeSchedule()

    fee = schedule.order_fee(qty=4, price=250, is_sell=False)

    assert fee == pytest.approx(1.99)


def test_futu_fee_schedule_scales_by_share_count_for_low_price_order() -> None:
    schedule = FutuFeeSchedule()

    fee = schedule.order_fee(qty=1_000, price=1, is_sell=False)

    assert fee == pytest.approx(9.9)


def test_futu_fee_schedule_adds_sell_side_regulatory_fees() -> None:
    schedule = FutuFeeSchedule(sec_fee_rate=0.0000278, taf_per_share=0.000166)

    fee = schedule.order_fee(qty=1_000, price=1, is_sell=True)

    assert fee == pytest.approx(10.0938)


def test_cost_model_roundtrip_uses_stock_quote_and_notional() -> None:
    model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.005,
        hyper_fee_per_fill=0.0005,
        futu_fee_schedule=FutuFeeSchedule(sec_fee_rate=0.0000278, taf_per_share=0.000166),
        notional_per_leg_usd=1_000,
    )
    stock = Quote("NVDA", bid=249.9, ask=250.0, provider_ts=1, recv_ts=1)
    sizing = plan_sizing(
        entry_stock_price=stock.ask,
        base_notional=1_000,
        max_dynamic_notional=2_200,
    )
    assert sizing is not None

    cost = model.roundtrip_cost(
        requires_stock_short=False,
        stock_quote=stock,
        planned_sizing=sizing,
    )

    slippage = 0.005 * 4
    hyper = 0.0005 * 2
    futu_buy = 1.99 / 1_000
    futu_sell = (1.99 + 250 * 4 * 0.0000278 + 4 * 0.000166) / 1_000
    assert cost == pytest.approx(slippage + hyper + futu_buy + futu_sell)


def test_cost_model_roundtrip_uses_dynamic_planned_notional_denominator() -> None:
    model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.005,
        hyper_fee_per_fill=0.0005,
        futu_fee_schedule=FutuFeeSchedule(sec_fee_rate=0.0000278, taf_per_share=0.000166),
        notional_per_leg_usd=1_000,
        max_dynamic_notional_per_leg_usd=2_200,
    )
    stock = Quote("MU", bid=1_499, ask=1_500, provider_ts=1, recv_ts=1)
    sizing = plan_sizing(
        entry_stock_price=stock.ask,
        base_notional=1_000,
        max_dynamic_notional=2_200,
    )
    assert sizing is not None

    cost = model.roundtrip_cost(
        requires_stock_short=False,
        stock_quote=stock,
        planned_sizing=sizing,
    )

    slippage = 0.005 * 4
    hyper = 0.0005 * 2
    futu_buy = 1.99 / 1_500
    futu_sell = (1.99 + 1_499 * 0.0000278 + 0.000166) / 1_500
    assert cost == pytest.approx(slippage + hyper + futu_buy + futu_sell)
