from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

import hyper_futu_gap_trader.cli as cli_module
from hyper_futu_gap_trader.cli import LiveApp
from hyper_futu_gap_trader.execution import (
    LivePosition,
    OpenPositionError,
    OrderResult,
    PositionStatus,
)
from hyper_futu_gap_trader.mappings import MarketMapping
from hyper_futu_gap_trader.strategy import CostModel, Direction, Quote


def config() -> SimpleNamespace:
    return SimpleNamespace(
        max_open_pairs=3,
        notional_per_leg_usd=1_000,
        max_quote_age_ms=2_000,
        min_entry_gap=0.01,
        min_expected_net_edge=0.0,
        max_daily_loss_usd=200,
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.0001,
        hyper_fee_per_fill=0.0001,
        futu_commission_per_share=0.0,
        futu_commission_min=0.0,
        futu_platform_per_share=0.0,
        futu_platform_min=0.0,
        futu_sec_fee_rate=0.0,
        futu_taf_per_share=0.0,
        futu_taf_max=0.0,
        stock_short_roundtrip_cost=0.0,
        cooldown_after_close_seconds=300,
        min_entry_persist_ms=2_000,
        sweep_target_gap=0.012,
        sweep_max_attempts_per_symbol=3,
        hyper_cap_safety_factor=0.95,
        max_open_notional_imbalance_ratio=0.20,
        hyper_notional_mode="MARGIN_LEVERAGE",
        hyper_margin_per_leg_usd=200,
        hyper_leverage=5,
    )


def quote(symbol: str, bid: float, ask: float, ts: int = 10_000) -> Quote:
    return Quote(symbol=symbol, bid=bid, ask=ask, provider_ts=ts, recv_ts=ts)


def position(mapping: MarketMapping) -> LivePosition:
    candidate = SimpleNamespace(
        mapping=mapping,
        direction=Direction.LONG_STOCK_SHORT_HYPER,
    )
    order = OrderResult("test", mapping.hyperliquid, "buy", 1, 1, 100, "1", True)
    return LivePosition(
        candidate=candidate,
        status=PositionStatus.OPEN,
        stock_qty=1,
        hyper_qty=1,
        stock_entry=order,
        hyper_entry=order,
    )


def entry_candidate(mapping: MarketMapping):
    result = cli_module.build_candidate(
        mapping=mapping,
        hyper_quote=quote(mapping.hyperliquid, 105, 105.1),
        stock_quote=quote(mapping.eodhd_symbol, 100, 100.1),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=CostModel(
            exit_gap=0.003,
            slippage_per_leg_per_fill=0.0001,
            hyper_fee_per_fill=0.0001,
            notional_per_leg_usd=1_000,
        ),
        min_entry_gap=0.012,
        hyper_notional_cap_usd=1_000,
    )
    assert result is not None
    return result


def short_stock_entry_candidate(mapping: MarketMapping):
    result = cli_module.build_candidate(
        mapping=mapping,
        hyper_quote=quote(mapping.hyperliquid, 100, 100.1),
        stock_quote=quote(mapping.eodhd_symbol, 105, 105.1),
        now_ms=10_000,
        max_quote_age_ms=2_000,
        cost_model=CostModel(
            exit_gap=0.003,
            slippage_per_leg_per_fill=0.0001,
            hyper_fee_per_fill=0.0001,
            notional_per_leg_usd=1_000,
        ),
        min_entry_gap=0.012,
        hyper_notional_cap_usd=1_000,
    )
    assert result is not None
    assert result.requires_stock_short
    return result


def test_prepare_entry_batch_marks_opening_symbols(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.positions = {}
    app.cooldowns = {}
    app.opening_symbols = set()
    app.trading_halted = False
    app.cost_model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.0001,
        hyper_fee_per_fill=0.0001,
        notional_per_leg_usd=1_000,
    )
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    app.mappings = (mapping,)
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1)}

    first = app._prepare_entry_batch(10_000)
    second = app._prepare_entry_batch(11_999)
    third = app._prepare_entry_batch(12_000)
    fourth = app._prepare_entry_batch(12_000)

    assert first == []
    assert second == []
    assert [item.mapping.hyperliquid for item in third] == ["xyz:AAA"]
    assert fourth == []
    assert app.opening_symbols == {"xyz:AAA"}


def test_shortable_refresh_retries_quickly_until_cache_is_complete() -> None:
    first = MarketMapping("xyz:AAA", "AAA.US")
    second = MarketMapping("xyz:BBB", "BBB.US")
    app = LiveApp.__new__(LiveApp)
    app.mappings = (first, second)
    app.shortable_cache = {}

    assert app._shortable_refresh_sleep_seconds() == cli_module.SHORTABLE_INCOMPLETE_RETRY_SECONDS

    app.shortable_cache = {first.eodhd_symbol: 10.0}

    assert app._shortable_refresh_sleep_seconds() == cli_module.SHORTABLE_INCOMPLETE_RETRY_SECONDS

    app.shortable_cache[second.eodhd_symbol] = 10.0

    assert app._shortable_refresh_sleep_seconds() == cli_module.SHORTABLE_REFRESH_SECONDS


@pytest.mark.asyncio
async def test_shortable_map_reads_cache_without_broker_call() -> None:
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    candidate = short_stock_entry_candidate(mapping)

    class Broker:
        async def is_shortable(self, *args, **kwargs):  # noqa: ANN002, ANN003
            raise AssertionError("hot path should not query Futu shortable state")

    app = LiveApp.__new__(LiveApp)
    app.lock = asyncio.Lock()
    app.stock_broker = Broker()
    app.shortable_cache = {mapping.eodhd_symbol: candidate.stock_qty}

    assert await app._shortable_map([candidate]) == {mapping.eodhd_symbol: True}

    app.shortable_cache = {mapping.eodhd_symbol: candidate.stock_qty - 1}

    assert await app._shortable_map([candidate]) == {mapping.eodhd_symbol: False}


@pytest.mark.asyncio
async def test_refresh_shortable_cache_uses_hyper_mid_and_throttles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_ref = MarketMapping("xyz:BBB", "BBB.US")
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    calls: list[tuple[str, float]] = []
    sleeps: list[float] = []

    class Broker:
        async def max_shortable_qty(self, symbol: str, price: float) -> float:
            calls.append((symbol, price))
            return 12.0

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(cli_module.asyncio, "sleep", fake_sleep)
    app = LiveApp.__new__(LiveApp)
    app.lock = asyncio.Lock()
    app.stock_broker = Broker()
    app.mappings = (missing_ref, mapping)
    app.stock_quotes = {}
    app.hyper_quotes = {mapping.hyperliquid: quote(mapping.hyperliquid, 100, 101)}
    app.shortable_cache = {}

    await app._refresh_shortable_cache()

    assert calls == [(mapping.eodhd_symbol, pytest.approx(100.5))]
    assert app.shortable_cache == {mapping.eodhd_symbol: 12.0}
    assert sleeps == [cli_module.SHORTABLE_QUERY_SPACING_S]


def test_prepare_entry_batch_enters_immediately_when_persistence_is_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.config.min_entry_persist_ms = 0
    app.positions = {}
    app.cooldowns = {}
    app.opening_symbols = set()
    app.trading_halted = False
    app.entry_persistence = {}
    app.cost_model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.0001,
        hyper_fee_per_fill=0.0001,
        notional_per_leg_usd=1_000,
    )
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    app.mappings = (mapping,)
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1)}

    selected = app._prepare_entry_batch(10_000)

    assert [item.mapping.hyperliquid for item in selected] == ["xyz:AAA"]


def test_prepare_entry_batch_skips_negative_expected_net_edge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.config.min_entry_persist_ms = 0
    app.config.min_entry_gap = 0.01
    app.config.min_expected_net_edge = 0
    app.positions = {}
    app.cooldowns = {}
    app.opening_symbols = set()
    app.trading_halted = False
    app.entry_persistence = {}
    app.hyper_total_notional_cap_usd = 1_000
    app.cost_model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.005,
        hyper_fee_per_fill=0.0005,
        notional_per_leg_usd=1_000,
    )
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    app.mappings = (mapping,)
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 102, 102.1)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1)}

    assert app._prepare_entry_batch(10_000) == []
    assert app.opening_symbols == set()


def test_prepare_entry_batch_caps_stock_notional_to_hyper_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.config.min_entry_persist_ms = 0
    app.config.max_open_pairs = 1
    app.hyper_total_notional_cap_usd = 350
    app.positions = {}
    app.cooldowns = {}
    app.opening_symbols = set()
    app.trading_halted = False
    app.entry_persistence = {}
    app.cost_model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.0001,
        hyper_fee_per_fill=0.0001,
        notional_per_leg_usd=1_000,
        hyper_notional_mode="MARGIN_LEVERAGE",
        hyper_margin_per_leg_usd=200,
        hyper_leverage=5,
    )
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    app.mappings = (mapping,)
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1)}

    selected = app._prepare_entry_batch(10_000)

    assert len(selected) == 1
    assert selected[0].stock_qty == 3
    assert selected[0].planned_stock_notional == pytest.approx(300.3)
    assert selected[0].planned_hyper_notional == pytest.approx(300.3)


def test_prepare_entry_batch_skips_when_hyper_slot_cannot_buy_one_share(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.config.min_entry_persist_ms = 0
    app.config.max_open_pairs = 1
    app.hyper_total_notional_cap_usd = 90
    app.positions = {}
    app.cooldowns = {}
    app.opening_symbols = set()
    app.trading_halted = False
    app.entry_persistence = {}
    app.cost_model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.0001,
        hyper_fee_per_fill=0.0001,
        notional_per_leg_usd=1_000,
        hyper_notional_mode="MARGIN_LEVERAGE",
        hyper_margin_per_leg_usd=200,
        hyper_leverage=5,
    )
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    app.mappings = (mapping,)
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1)}

    assert app._prepare_entry_batch(10_000) == []


def test_prepare_entry_batch_resets_persistence_when_gap_disappears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.positions = {}
    app.cooldowns = {}
    app.opening_symbols = set()
    app.trading_halted = False
    app.cost_model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.0001,
        hyper_fee_per_fill=0.0001,
        notional_per_leg_usd=1_000,
    )
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    app.mappings = (mapping,)
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1, 10_000)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1)}

    assert app._prepare_entry_batch(10_000) == []
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 100, 100.1, 10_500)}
    assert app._prepare_entry_batch(10_500) == []
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1, 11_000)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1, 11_000)}
    assert app._prepare_entry_batch(11_000) == []

    assert app._prepare_entry_batch(12_999) == []
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1, 13_000)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1, 13_000)}
    selected = app._prepare_entry_batch(13_000)

    assert [item.mapping.hyperliquid for item in selected] == ["xyz:AAA"]


def test_prepare_entry_batch_skips_when_trading_halted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.positions = {}
    app.cooldowns = {}
    app.opening_symbols = set()
    app.trading_halted = True
    app.cost_model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.0001,
        hyper_fee_per_fill=0.0001,
        notional_per_leg_usd=1_000,
    )
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    app.mappings = (mapping,)
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1)}

    assert app._prepare_entry_batch(10_000) == []


def test_prepare_entry_batch_ignores_pre_entry_quotes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.config.min_entry_persist_ms = 0
    app.entry_start_ms = 10_000
    app.positions = {}
    app.cooldowns = {}
    app.opening_symbols = set()
    app.trading_halted = False
    app.entry_persistence = {}
    app.cost_model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.0001,
        hyper_fee_per_fill=0.0001,
        notional_per_leg_usd=1_000,
    )
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    app.mappings = (mapping,)
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1, 9_999)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1, 10_000)}

    assert app._prepare_entry_batch(10_000) == []

    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1, 10_000)}

    selected = app._prepare_entry_batch(10_000)

    assert [item.mapping.hyperliquid for item in selected] == ["xyz:AAA"]


@pytest.mark.asyncio
async def test_quote_callback_does_not_wait_for_execution_under_lock() -> None:
    app = LiveApp.__new__(LiveApp)
    app.lock = asyncio.Lock()
    app.hyper_quotes = {}
    app._prepare_entry_batch = lambda now_ms: []  # noqa: ARG005
    app._execute_entry_batch = lambda selected: (_ for _ in ()).throw(AssertionError(selected))

    await app.on_hyper_quote(quote("xyz:AAA", 1, 2))

    assert "xyz:AAA" in app.hyper_quotes
    assert not app.lock.locked()


@pytest.mark.asyncio
async def test_open_sweep_position_retries_zero_fill_while_gap_remains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_now_ms", lambda: 10_000)
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    candidate = entry_candidate(mapping)
    events: list[tuple[str, dict]] = []

    class RetryingExecution:
        def __init__(self) -> None:
            self.calls = 0

        async def open_position(self, current):
            self.calls += 1
            if self.calls == 1:
                zero_stock = OrderResult("futu", "AAA", "buy", current.stock_qty, 0, 0, "s0", False)
                zero_hyper = OrderResult(
                    "hyperliquid",
                    "xyz:AAA",
                    "sell",
                    1,
                    0,
                    0,
                    "h0",
                    False,
                )
                raise OpenPositionError(
                    "zero fill",
                    stock_result=zero_stock,
                    hyper_result=zero_hyper,
                )
            stock_order = OrderResult(
                "futu",
                "AAA",
                "buy",
                current.stock_qty,
                current.stock_qty,
                current.stock_quote.ask,
                "s1",
                True,
            )
            hyper_qty = current.planned_hyper_notional / current.hyper_quote.bid
            hyper_order = OrderResult(
                "hyperliquid",
                "xyz:AAA",
                "sell",
                hyper_qty,
                hyper_qty,
                current.hyper_quote.bid,
                "h1",
                True,
            )
            return LivePosition(
                candidate=current,
                status=PositionStatus.OPEN,
                stock_qty=current.stock_qty,
                hyper_qty=hyper_qty,
                stock_entry=stock_order,
                hyper_entry=hyper_order,
            )

    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.config.sweep_max_attempts_per_symbol = 3
    app.config.sweep_target_gap = 0.012
    app.execution = RetryingExecution()
    app.audit = SimpleNamespace(write=lambda event, **fields: events.append((event, fields)))
    app.entry_start_ms = 0
    app.cost_model = CostModel(
        exit_gap=0.003,
        slippage_per_leg_per_fill=0.0001,
        hyper_fee_per_fill=0.0001,
        notional_per_leg_usd=1_000,
    )
    app.hyper_quotes = {"xyz:AAA": quote("xyz:AAA", 105, 105.1)}
    app.stock_quotes = {"AAA": quote("AAA", 100, 100.1)}

    position_result = await app._open_sweep_position(candidate)

    assert position_result.stock_qty == candidate.stock_qty
    assert app.execution.calls == 2
    assert any(event == "sweep_attempt_unfilled" for event, _ in events)
    assert any(event == "sweep_attempt_filled" for event, _ in events)


def test_prepare_exit_batch_marks_stale_position_for_forced_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.closing_symbols = set()
    app.trading_halted = False
    app.audit = SimpleNamespace(write=lambda *args, **kwargs: None)
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    app.positions = {"xyz:AAA": position(mapping)}
    app.hyper_quotes = {"xyz:AAA": Quote("xyz:AAA", 105, 105.1, 5_000, 5_000)}
    app.stock_quotes = {"AAA": Quote("AAA", 100, 100.1, 10_000, 10_000)}

    to_close = app._prepare_exit_batch(10_000)

    assert len(to_close) == 1
    assert to_close[0][0] == "xyz:AAA"
    assert app.closing_symbols == {"xyz:AAA"}


def test_daily_loss_breach_halts_new_entries() -> None:
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.audit = SimpleNamespace(write=lambda *args, **kwargs: None)
    app.daily_realized_pnl_usd = -199.0
    app.trading_halted = False

    app._apply_realized_pnl(-2.0)

    assert app.daily_realized_pnl_usd == -201.0
    assert app.trading_halted


def test_entry_diagnostics_reports_best_gap_and_stale_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.config.max_quote_age_ms = 2_000
    app.positions = {}
    app.opening_symbols = set()
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    stale_mapping = MarketMapping("xyz:BBB", "BBB.US")
    missing_mapping = MarketMapping("xyz:CCC", "CCC.US")
    app.mappings = (mapping, stale_mapping, missing_mapping)
    app.hyper_quotes = {
        "xyz:AAA": quote("xyz:AAA", 105, 105.1, 10_000),
        "xyz:BBB": quote("xyz:BBB", 50, 50.1, 7_000),
    }
    app.stock_quotes = {
        "AAA": quote("AAA", 100, 100.1, 10_000),
        "BBB": quote("BBB", 49, 49.1, 10_000),
    }

    diagnostics = app._entry_diagnostics(10_000)

    assert diagnostics["valid_pairs"] == 1
    assert diagnostics["stale_hyper"] == 1
    assert diagnostics["missing_hyper"] == 1
    assert diagnostics["above_entry_gap"] == 1
    assert diagnostics["best_hyper"] == "xyz:AAA"
    assert diagnostics["best_gap"] > 0.01


def test_entry_diagnostics_reports_pre_entry_quote_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.entry_start_ms = 10_000
    app.positions = {}
    app.opening_symbols = set()
    hyper_pre_mapping = MarketMapping("xyz:AAA", "AAA.US")
    stock_pre_mapping = MarketMapping("xyz:BBB", "BBB.US")
    app.mappings = (hyper_pre_mapping, stock_pre_mapping)
    app.hyper_quotes = {
        "xyz:AAA": quote("xyz:AAA", 105, 105.1, 9_999),
        "xyz:BBB": quote("xyz:BBB", 105, 105.1, 10_000),
    }
    app.stock_quotes = {
        "AAA": quote("AAA", 100, 100.1, 10_000),
        "BBB": quote("BBB", 100, 100.1, 9_999),
    }

    diagnostics = app._entry_diagnostics(10_000)

    assert diagnostics["valid_pairs"] == 0
    assert diagnostics["pre_entry_hyper"] == 1
    assert diagnostics["pre_entry_stock"] == 1
    assert diagnostics["entry_start_ms"] == 10_000


def test_us_equity_market_day_rejects_weekends_and_holidays() -> None:
    saturday = datetime(2026, 6, 20, 3, 30, tzinfo=cli_module.ET)
    juneteenth = datetime(2026, 6, 19, 3, 30, tzinfo=cli_module.ET)
    monday = datetime(2026, 6, 22, 3, 30, tzinfo=cli_module.ET)

    assert not cli_module._is_us_equity_market_day(saturday)
    assert not cli_module._is_us_equity_market_day(juneteenth)
    assert cli_module._is_us_equity_market_day(monday)


@pytest.mark.asyncio
async def test_wait_until_prewarm_start_exits_on_market_holiday(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001
            return datetime(2026, 6, 19, 3, 31, tzinfo=tz or cli_module.ET)

    events: list[tuple[str, dict]] = []
    audit = SimpleNamespace(write=lambda event, **fields: events.append((event, fields)))
    monkeypatch.setattr(cli_module, "datetime", FixedDateTime)

    assert not await cli_module._wait_until_prewarm_start(audit)
    assert events[0][0] == "not_us_equity_market_day_exit"


@pytest.mark.asyncio
async def test_wait_until_prewarm_start_accepts_monday_prewarm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001
            return datetime(2026, 6, 22, 3, 30, tzinfo=tz or cli_module.ET)

    audit = SimpleNamespace(write=lambda *args, **kwargs: None)
    monkeypatch.setattr(cli_module, "datetime", FixedDateTime)

    assert await cli_module._wait_until_prewarm_start(audit)


def test_prepare_exit_batch_closes_positions_when_trading_halted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_module, "_is_entry_window", lambda: True)
    app = LiveApp.__new__(LiveApp)
    app.config = config()
    app.closing_symbols = set()
    app.trading_halted = True
    app.audit = SimpleNamespace(write=lambda *args, **kwargs: None)
    mapping = MarketMapping("xyz:AAA", "AAA.US")
    app.positions = {"xyz:AAA": position(mapping)}
    app.hyper_quotes = {"xyz:AAA": Quote("xyz:AAA", 105, 105.1, 10_000, 10_000)}
    app.stock_quotes = {"AAA": Quote("AAA", 100, 100.1, 10_000, 10_000)}

    to_close = app._prepare_exit_batch(10_000)

    assert len(to_close) == 1
    assert app.closing_symbols == {"xyz:AAA"}
