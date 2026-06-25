from __future__ import annotations

import threading
from types import SimpleNamespace

import pandas as pd
import pytest

from hyper_futu_gap_trader.adapters.futu_trade import FutuTradeAdapter, _round_stock_price


class FakeTradeContext:
    def __init__(self) -> None:
        self.calls = 0
        self.cancel_calls = []

    def order_list_query(self, **kwargs):
        self.calls += 1
        return 0, pd.DataFrame(
            [
                {
                    "order_id": kwargs.get("order_id", "1"),
                    "dealt_qty": 1 if self.calls >= 2 else 0,
                    "dealt_avg_price": 100,
                    "order_status": "FILLED_ALL" if self.calls >= 2 else "SUBMITTED",
                }
            ]
        )

    def modify_order(self, **kwargs):
        self.cancel_calls.append(kwargs)
        return 0, pd.DataFrame([{"order_id": kwargs.get("order_id", "1")}])


class NeverFilledTradeContext(FakeTradeContext):
    def order_list_query(self, **kwargs):
        self.calls += 1
        return 0, pd.DataFrame(
            [
                {
                    "order_id": kwargs.get("order_id", "1"),
                    "dealt_qty": 0,
                    "dealt_avg_price": 100,
                    "order_status": "SUBMITTED",
                }
            ]
        )


def test_wait_for_fill_fast_polls_initially() -> None:
    adapter = FutuTradeAdapter.__new__(FutuTradeAdapter)
    adapter.ctx = FakeTradeContext()
    adapter.trd_env = "REAL"
    adapter.acc_id = 1

    filled_qty, avg_price, status = adapter._wait_for_fill(
        order_id="1",
        requested_qty=1,
        timeout_seconds=1,
        fast_poll_seconds=1,
        fast_poll_interval_seconds=0.001,
    )

    assert filled_qty == 1
    assert avg_price == 100
    assert status == "FILLED_ALL"
    assert adapter.ctx.calls == 2


def test_cached_order_push_can_complete_wait_for_fill() -> None:
    adapter = FutuTradeAdapter.__new__(FutuTradeAdapter)
    adapter.ctx = FakeTradeContext()
    adapter.trd_env = "REAL"
    adapter.acc_id = 1
    adapter._order_updates = {}
    adapter._order_updates_lock = threading.Lock()
    adapter._record_order_update(
        pd.DataFrame(
            [
                {
                    "order_id": "push-1",
                    "dealt_qty": 1,
                    "dealt_avg_price": 101,
                    "order_status": "FILLED_ALL",
                }
            ]
        )
    )

    filled_qty, avg_price, status = adapter._wait_for_fill(
        order_id="push-1",
        requested_qty=1,
        timeout_seconds=1,
    )

    assert filled_qty == 1
    assert avg_price == 101
    assert status == "FILLED_ALL; source=push"
    assert adapter.ctx.calls == 0


def test_wait_for_fill_cancels_unfilled_order_on_timeout() -> None:
    adapter = FutuTradeAdapter.__new__(FutuTradeAdapter)
    adapter.ctx = NeverFilledTradeContext()
    adapter.trd_env = "REAL"
    adapter.acc_id = 1

    filled_qty, avg_price, status = adapter._wait_for_fill(
        order_id="unfilled-1",
        requested_qty=1,
        timeout_seconds=0.02,
        fast_poll_seconds=0,
        slow_poll_interval_seconds=0.001,
    )

    assert filled_qty == 0
    assert avg_price == 100
    assert "cancel_submitted" in status
    assert adapter.ctx.cancel_calls
    assert adapter.ctx.cancel_calls[0]["order_id"] == "unfilled-1"


def test_round_stock_price_preserves_taker_direction() -> None:
    assert _round_stock_price(100.101, "buy") == 100.11
    assert _round_stock_price(100.109, "sell") == 100.10
    assert _round_stock_price(100.109, "sell_short") == 100.10


def test_short_stock_uses_normal_sell_side_for_futu_us_short() -> None:
    trd_side = SimpleNamespace(BUY="BUY", SELL="SELL", SELL_SHORT="SELL_SHORT")
    adapter = FutuTradeAdapter.__new__(FutuTradeAdapter)

    assert adapter._trd_side(trd_side, "sell_short") == "SELL"


def test_max_shortable_qty_uses_extended_session() -> None:
    class FakeShortableContext:
        def __init__(self) -> None:
            self.calls = []

        def acctradinginfo_query(
            self,
            order_type,
            code,
            price,
            trd_env="REAL",
            acc_id=0,
            session="N/A",
        ):
            self.calls.append(
                {
                    "order_type": order_type,
                    "code": code,
                    "price": price,
                    "trd_env": trd_env,
                    "acc_id": acc_id,
                    "session": session,
                }
            )
            return 0, pd.DataFrame([{"max_sell_short": 12}])

    adapter = FutuTradeAdapter.__new__(FutuTradeAdapter)
    adapter.ctx = FakeShortableContext()
    adapter.trd_env = "REAL"
    adapter.acc_id = 1
    adapter._extended_session = lambda: "ALL"

    assert adapter._max_shortable_qty("US.AAA", 101.5) == 12.0
    assert adapter.ctx.calls == [
        {
            "order_type": "NORMAL",
            "code": "US.AAA",
            "price": 101.5,
            "trd_env": "REAL",
            "acc_id": 1,
            "session": "ALL",
        }
    ]


@pytest.mark.asyncio
async def test_max_shortable_qty_exposes_raw_qty_and_is_shortable_reuses_it() -> None:
    adapter = FutuTradeAdapter.__new__(FutuTradeAdapter)
    calls: list[tuple[str, float]] = []

    def fake_max_shortable_qty(code: str, reference_price: float) -> float:
        calls.append((code, reference_price))
        return 7.0

    adapter._max_shortable_qty = fake_max_shortable_qty

    assert await adapter.max_shortable_qty("AAA", 101.5) == 7.0
    assert await adapter.is_shortable("US.AAA", 7, 102.5)
    assert not await adapter.is_shortable("AAA", 8, 103.5)
    assert calls == [
        ("US.AAA", 101.5),
        ("US.AAA", 102.5),
        ("US.AAA", 103.5),
    ]
