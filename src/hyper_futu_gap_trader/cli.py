from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import date, datetime
from datetime import time as dt_time
from zoneinfo import ZoneInfo

from hyperliquid.utils import constants

from hyper_futu_gap_trader.adapters.eodhd import EodhdQuoteStream
from hyper_futu_gap_trader.adapters.futu_market import FutuOrderBookStream, FutuQuotePollStream
from hyper_futu_gap_trader.adapters.futu_trade import FutuTradeAdapter
from hyper_futu_gap_trader.adapters.hyperliquid_market import (
    HyperliquidBboPollStream,
    HyperliquidBboStream,
)
from hyper_futu_gap_trader.adapters.hyperliquid_trade import (
    HyperliquidTradeAdapter,
    SimulatedHyperliquidTradeAdapter,
)
from hyper_futu_gap_trader.audit import AuditLogger
from hyper_futu_gap_trader.config import ConfigError, LiveTraderConfig
from hyper_futu_gap_trader.execution import (
    ClosePositionError,
    ExecutionConfig,
    ExecutionEngine,
    LivePosition,
    OpenPositionError,
    OrderResult,
    PositionStatus,
    estimate_position_pnl,
)
from hyper_futu_gap_trader.futu_setup import load_futu_doctor_config, run_futu_doctor
from hyper_futu_gap_trader.mappings import DEFAULT_MAPPINGS
from hyper_futu_gap_trader.strategy import (
    Candidate,
    CostModel,
    FutuFeeSchedule,
    Quote,
    build_candidate,
    select_top_candidates,
)

ET = ZoneInfo("America/New_York")
PREWARM_START = dt_time(3, 30)
# Quote feeds and shortable warmup start at prewarm so the shortable cache is fully
# filled before 04:00. Entry stays gated by _is_entry_window / entry_start_ms, so
# starting feeds early never places orders before the entry window.
SCAN_START = PREWARM_START
ENTRY_START = dt_time(4, 0)
ENTRY_END = dt_time(9, 30)
RAPID_SCAN_INTERVAL_SECONDS = 0.05
SHORTABLE_QUERY_SPACING_S = 3.5
SHORTABLE_INCOMPLETE_RETRY_SECONDS = 5
SHORTABLE_REFRESH_SECONDS = 120
# Hard-coded; extend each year. Half-days (e.g. day after Thanksgiving, Christmas
# Eve) are not modeled because the premarket entry window closes before any early
# close. Update this set before the listed dates run out.
US_EQUITY_MARKET_HOLIDAYS = frozenset(
    {
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),
    }
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hyper-futu-gap-trader")
    sub = parser.add_subparsers(dest="command", required=True)
    trade = sub.add_parser("trade-live", help="Start the gap trader using FUTU_TRD_ENV.")
    trade.add_argument("--env", default=".env")
    futu = sub.add_parser("futu-doctor", help="Check Futu OpenD, futu-api, account, and trade env.")
    futu.add_argument("--env", default=".env")
    futu.add_argument("--trd-env", choices=("REAL", "SIMULATE"), default=None)
    futu.add_argument("--skip-unlock", action="store_true")
    futu.add_argument("--json", action="store_true", dest="json_output")
    args = parser.parse_args(argv)
    if args.command == "trade-live":
        try:
            config = LiveTraderConfig.from_env_file(args.env)
            asyncio.run(run_live(config))
        except ConfigError as exc:
            sys.stderr.write(f"config error: {exc}\n")
            return 2
        return 0
    if args.command == "futu-doctor":
        try:
            config = load_futu_doctor_config(
                args.env,
                trd_env_override=args.trd_env,
                unlock=not args.skip_unlock,
            )
            result = run_futu_doctor(config)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"futu doctor config error: {exc}\n")
            return 2
        if args.json_output:
            sys.stdout.write(json.dumps(result.to_dict(), indent=2, sort_keys=True) + "\n")
        else:
            sys.stdout.write(result.to_text() + "\n")
        return 0 if result.ok else 1
    parser.error(f"unsupported command: {args.command}")
    return 2


class LiveApp:
    def __init__(self, config: LiveTraderConfig, *, audit: AuditLogger | None = None) -> None:
        self.config = config
        self.audit = audit or AuditLogger()
        self.hyper_quotes: dict[str, Quote] = {}
        self.stock_quotes: dict[str, Quote] = {}
        self.positions: dict[str, LivePosition] = {}
        self.cooldowns: dict[str, float] = {}
        self.opening_symbols: set[str] = set()
        self.closing_symbols: set[str] = set()
        self.entry_persistence: dict[str, tuple[str, int]] = {}
        self.shortable_cache: dict[str, float] = {}
        self.entry_start_ms = _entry_start_ms_today()
        self.hyper_total_notional_cap_usd = self._configured_hyper_total_notional_cap()
        self.daily_realized_pnl_usd = 0.0
        self.trading_halted = False
        self.mappings = DEFAULT_MAPPINGS
        self.lock = asyncio.Lock()
        self.cost_model = CostModel(
            exit_gap=config.exit_gap,
            slippage_per_leg_per_fill=config.slippage_per_leg_per_fill,
            hyper_fee_per_fill=config.hyper_fee_per_fill,
            futu_fee_schedule=FutuFeeSchedule(
                commission_per_share=config.futu_commission_per_share,
                commission_min=config.futu_commission_min,
                platform_per_share=config.futu_platform_per_share,
                platform_min=config.futu_platform_min,
                sec_fee_rate=config.futu_sec_fee_rate,
                taf_per_share=config.futu_taf_per_share,
                taf_max=config.futu_taf_max,
            ),
            notional_per_leg_usd=config.notional_per_leg_usd,
            max_dynamic_notional_per_leg_usd=config.max_dynamic_notional_per_leg_usd,
            hyper_notional_mode=config.hyper_notional_mode,
            hyper_margin_per_leg_usd=config.hyper_margin_per_leg_usd,
            hyper_leverage=config.hyper_leverage,
            stock_short_roundtrip_cost=config.stock_short_roundtrip_cost,
        )
        self.stock_broker = FutuTradeAdapter(
            host=config.futu_opend_host,
            port=config.futu_opend_port,
            acc_id=config.futu_acc_id,
            unlock_password=config.futu_unlock_password,
            trd_env=config.futu_trd_env,
            skip_unlock=config.futu_skip_unlock,
        )
        if config.hyperliquid_trd_env == "SIMULATE":
            self.hyper_broker = SimulatedHyperliquidTradeAdapter(leverage=config.hyper_leverage)
        else:
            api_url = (
                constants.TESTNET_API_URL
                if config.hyperliquid_trd_env == "TESTNET"
                else constants.MAINNET_API_URL
            )
            self.hyper_broker = HyperliquidTradeAdapter(
                private_key=config.hyperliquid_private_key,
                wallet_address=config.hyperliquid_wallet_address,
                vault_address=config.hyperliquid_vault_address,
                api_url=api_url,
                hyper_symbols=[mapping.hyperliquid for mapping in DEFAULT_MAPPINGS],
                leverage=config.hyper_leverage,
                is_cross=config.hyper_is_cross,
            )
        self.execution = ExecutionEngine(
            stock_broker=self.stock_broker,
            hyper_broker=self.hyper_broker,
            config=ExecutionConfig(
                notional_per_leg_usd=config.notional_per_leg_usd,
                slippage_per_leg_per_fill=config.slippage_per_leg_per_fill,
                entry_taker_target_gap=config.sweep_target_gap,
                entry_taker_slippage_per_leg=config.entry_taker_slippage_per_leg,
                max_open_notional_imbalance_ratio=config.max_open_notional_imbalance_ratio,
            ),
            audit=self.audit,
        )

    async def run(self) -> None:
        try:
            await self.stock_broker.connect()
            await self.hyper_broker.connect()
            await self._refresh_hyper_notional_cap()
            if not await self._wait_until_scan_start():
                return
            self.entry_start_ms = _entry_start_ms_today()
            self.audit.write(
                "live_trader_started",
                mappings=len(DEFAULT_MAPPINGS),
                hyper_notional_mode=self.config.hyper_notional_mode,
                hyper_margin_per_leg_usd=self.config.hyper_margin_per_leg_usd,
                hyper_leverage=self.config.hyper_leverage,
                hyper_is_cross=self.config.hyper_is_cross,
                prewarm_start_et=PREWARM_START.isoformat(),
                scan_start_et=SCAN_START.isoformat(),
                entry_start_et=ENTRY_START.isoformat(),
                entry_start_ms=self.entry_start_ms,
                rapid_scan_interval_seconds=RAPID_SCAN_INTERVAL_SECONDS,
                sweep_target_gap=self.config.sweep_target_gap,
                sweep_max_attempts_per_symbol=self.config.sweep_max_attempts_per_symbol,
                max_open_notional_imbalance_ratio=self.config.max_open_notional_imbalance_ratio,
                hyper_total_notional_cap_usd=self.hyper_total_notional_cap_usd,
            )
            hyper_stream = HyperliquidBboStream(mappings=DEFAULT_MAPPINGS)
            hyper_poll_stream = HyperliquidBboPollStream(mappings=DEFAULT_MAPPINGS)
            eodhd_stream = EodhdQuoteStream(
                token=self.config.eodhd_api_token,
                mappings=DEFAULT_MAPPINGS,
            )
            futu_quote_stream = FutuOrderBookStream(
                host=self.config.futu_opend_host,
                port=self.config.futu_opend_port,
                mappings=DEFAULT_MAPPINGS,
            )
            futu_quote_refresh = FutuQuotePollStream(
                host=self.config.futu_opend_host,
                port=self.config.futu_opend_port,
                mappings=DEFAULT_MAPPINGS,
                poll_interval_seconds=1.0,
            )
            tasks = [
                asyncio.create_task(hyper_stream.run(self.on_hyper_quote)),
                asyncio.create_task(hyper_poll_stream.run(self.on_hyper_quote)),
                asyncio.create_task(eodhd_stream.run(self.on_stock_quote)),
                asyncio.create_task(futu_quote_stream.run(self.on_stock_quote)),
                asyncio.create_task(futu_quote_refresh.run(self.on_stock_quote)),
                asyncio.create_task(self.close_monitor()),
                asyncio.create_task(self.rapid_scan_monitor()),
                asyncio.create_task(self.shortable_refresh_monitor()),
                asyncio.create_task(self.hyper_budget_monitor()),
                asyncio.create_task(self.quote_feed_health_monitor()),
                asyncio.create_task(self.entry_diagnostics_monitor()),
                asyncio.create_task(self.session_shutdown_monitor()),
            ]
            done, pending = await asyncio.wait(
                tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc is not None:
                    raise exc
        finally:
            await self._close_brokers()

    async def on_hyper_quote(self, quote: Quote) -> None:
        async with self.lock:
            self.hyper_quotes[quote.symbol] = quote
            selected = self._prepare_entry_batch(_now_ms())
        if selected:
            await self._execute_entry_batch(selected)

    async def on_stock_quote(self, quote: Quote) -> None:
        async with self.lock:
            self.stock_quotes[quote.symbol] = quote
            selected = self._prepare_entry_batch(_now_ms())
        if selected:
            await self._execute_entry_batch(selected)

    async def evaluate_entries(self, now_ms: int) -> None:
        async with self.lock:
            selected = self._prepare_entry_batch(now_ms)
        if selected:
            await self._execute_entry_batch(selected)

    def _prepare_entry_batch(self, now_ms: int) -> list[Candidate]:
        if self.trading_halted:
            return []
        if not _is_entry_window():
            return []
        available_slots = self.config.max_open_pairs - len(self.positions) - len(self.opening_symbols)
        if available_slots <= 0:
            return []
        hyper_cap_per_slot = self._hyper_notional_cap_per_slot(available_slots)
        if hyper_cap_per_slot is not None and hyper_cap_per_slot <= 0:
            return []
        blocked = set(self.positions) | {
            symbol for symbol, until in self.cooldowns.items() if time.time() < until
        } | self.opening_symbols
        entry_start_ms = getattr(self, "entry_start_ms", 0)
        raw_candidates = []
        for mapping in self.mappings:
            hyper_quote = self.hyper_quotes.get(mapping.hyperliquid)
            stock_quote = self.stock_quotes.get(mapping.eodhd_symbol)
            if hyper_quote is None or stock_quote is None:
                continue
            if not _quote_received_after_entry_start(hyper_quote, entry_start_ms):
                continue
            if not _quote_received_after_entry_start(stock_quote, entry_start_ms):
                continue
            candidate = build_candidate(
                mapping=mapping,
                hyper_quote=hyper_quote,
                stock_quote=stock_quote,
                now_ms=now_ms,
                max_quote_age_ms=self.config.max_quote_age_ms,
                cost_model=self.cost_model,
                min_entry_gap=self.config.min_entry_gap,
                hyper_notional_cap_usd=hyper_cap_per_slot,
            )
            if candidate is not None:
                if candidate.expected_net_edge < self.config.min_expected_net_edge:
                    continue
                raw_candidates.append(candidate)
        raw_candidates = self._filter_persistent_entry_candidates(raw_candidates, now_ms)

        prelim = select_top_candidates(
            raw_candidates,
            max_open_pairs=available_slots,
            blocked_hyper_symbols=blocked,
            stock_shortable={
                candidate.mapping.eodhd_symbol: True
                for candidate in raw_candidates
                if candidate.requires_stock_short
            },
        )
        for candidate in prelim:
            self.opening_symbols.add(candidate.mapping.hyperliquid)
        return prelim

    def _filter_persistent_entry_candidates(
        self,
        candidates: list[Candidate],
        now_ms: int,
    ) -> list[Candidate]:
        if self.config.min_entry_persist_ms <= 0:
            getattr(self, "entry_persistence", {}).clear()
            return candidates
        persistence = getattr(self, "entry_persistence", None)
        if persistence is None:
            persistence = {}
            self.entry_persistence = persistence
        current_symbols = {candidate.mapping.hyperliquid for candidate in candidates}
        for symbol in list(persistence):
            if symbol not in current_symbols:
                persistence.pop(symbol, None)

        ready: list[Candidate] = []
        for candidate in candidates:
            symbol = candidate.mapping.hyperliquid
            direction = str(candidate.direction)
            existing = persistence.get(symbol)
            if existing is None or existing[0] != direction:
                persistence[symbol] = (direction, now_ms)
                continue
            first_seen_ms = existing[1]
            if now_ms - first_seen_ms >= self.config.min_entry_persist_ms:
                ready.append(candidate)
        return ready

    async def _execute_entry_batch(self, candidates: list[Candidate]) -> None:
        if not candidates:
            return
        shortable = await self._shortable_map(candidates)
        selected = select_top_candidates(
            candidates,
            max_open_pairs=len(candidates),
            blocked_hyper_symbols=set(),
            stock_shortable=shortable,
        )
        if not selected:
            async with self.lock:
                for candidate in candidates:
                    self.opening_symbols.discard(candidate.mapping.hyperliquid)
            return
        self.audit.write(
            "entry_candidates_selected",
            candidates=[
                {
                    "hyper": item.mapping.hyperliquid,
                    "stock": item.mapping.eodhd_symbol,
                    "direction": item.direction,
                    "entry_gap": item.entry_gap,
                    "expected_net_edge": item.expected_net_edge,
                    "estimated_roundtrip_cost": item.estimated_roundtrip_cost,
                    "stock_qty": item.stock_qty,
                    "planned_stock_notional": item.planned_stock_notional,
                    "planned_hyper_notional": item.planned_hyper_notional,
                    "dynamic_notional_used": item.dynamic_notional_used,
                    "dynamic_notional_reason": item.dynamic_notional_reason,
                    "sweep_target_gap": self.config.sweep_target_gap,
                }
                for item in selected
            ],
        )
        results = await asyncio.gather(
            *(self._open_sweep_position(candidate) for candidate in selected),
            return_exceptions=True,
        )
        for candidate, result in zip(selected, results, strict=True):
            await self._record_open_result(candidate, result)
        async with self.lock:
            selected_symbols = {candidate.mapping.hyperliquid for candidate in selected}
            for candidate in candidates:
                if candidate.mapping.hyperliquid not in selected_symbols:
                    self.opening_symbols.discard(candidate.mapping.hyperliquid)

    async def _record_open_result(self, candidate: Candidate, result: LivePosition | Exception) -> None:
        async with self.lock:
            self.opening_symbols.discard(candidate.mapping.hyperliquid)
            if isinstance(result, Exception):
                self.audit.write(
                    "open_position_failed",
                    hyper_symbol=candidate.mapping.hyperliquid,
                    error=str(result),
                )
                if (
                    isinstance(result, OpenPositionError)
                    and result.unwind_pnl_usd is not None
                ):
                    self._apply_realized_pnl(result.unwind_pnl_usd)
                self.cooldowns[candidate.mapping.hyperliquid] = (
                    time.time() + self.config.cooldown_after_close_seconds
                )
            else:
                self.positions[candidate.mapping.hyperliquid] = result

    async def close_monitor(self) -> None:
        while True:
            await asyncio.sleep(0.25)
            async with self.lock:
                to_close = self._prepare_exit_batch(_now_ms())
            if to_close:
                await self._execute_exit_batch(to_close)

    async def rapid_scan_monitor(self) -> None:
        while True:
            await asyncio.sleep(RAPID_SCAN_INTERVAL_SECONDS)
            await self.evaluate_entries(_now_ms())

    async def hyper_budget_monitor(self) -> None:
        while True:
            await asyncio.sleep(5)
            await self._refresh_hyper_notional_cap()

    async def quote_feed_health_monitor(self) -> None:
        while True:
            await asyncio.sleep(5)
            now_ms = _now_ms()
            async with self.lock:
                hyper_ages = [now_ms - quote.provider_ts for quote in self.hyper_quotes.values()]
                stock_ages = [now_ms - quote.provider_ts for quote in self.stock_quotes.values()]
                hyper_fresh = sum(age <= self.config.max_quote_age_ms for age in hyper_ages)
                stock_fresh = sum(age <= self.config.max_quote_age_ms for age in stock_ages)
            self.audit.write(
                "quote_feed_health",
                hyper_quotes=len(hyper_ages),
                stock_quotes=len(stock_ages),
                hyper_fresh=hyper_fresh,
                stock_fresh=stock_fresh,
                max_hyper_age_ms=max(hyper_ages) if hyper_ages else None,
                max_stock_age_ms=max(stock_ages) if stock_ages else None,
                max_quote_age_ms=self.config.max_quote_age_ms,
            )

    async def entry_diagnostics_monitor(self) -> None:
        while True:
            await asyncio.sleep(1)
            now_ms = _now_ms()
            async with self.lock:
                diagnostics = self._entry_diagnostics(now_ms)
            self.audit.write("entry_diagnostics", **diagnostics)

    def _entry_diagnostics(self, now_ms: int) -> dict:
        missing_hyper = 0
        missing_stock = 0
        stale_hyper = 0
        stale_stock = 0
        pre_entry_hyper = 0
        pre_entry_stock = 0
        valid_pairs = 0
        above_entry_gap = 0
        top: list[dict] = []
        entry_start_ms = getattr(self, "entry_start_ms", 0)
        for mapping in self.mappings:
            hyper_quote = self.hyper_quotes.get(mapping.hyperliquid)
            stock_quote = self.stock_quotes.get(mapping.eodhd_symbol)
            if hyper_quote is None:
                missing_hyper += 1
                continue
            if stock_quote is None:
                missing_stock += 1
                continue
            if not _quote_received_after_entry_start(hyper_quote, entry_start_ms):
                pre_entry_hyper += 1
                continue
            if not _quote_received_after_entry_start(stock_quote, entry_start_ms):
                pre_entry_stock += 1
                continue
            hyper_age_ms = now_ms - hyper_quote.provider_ts
            stock_age_ms = now_ms - stock_quote.provider_ts
            if hyper_age_ms > self.config.max_quote_age_ms:
                stale_hyper += 1
                continue
            if stock_age_ms > self.config.max_quote_age_ms:
                stale_stock += 1
                continue
            if not hyper_quote.valid() or not stock_quote.valid():
                continue
            valid_pairs += 1
            gap, direction = _best_gap(hyper_quote, stock_quote)
            if gap >= self.config.min_entry_gap:
                above_entry_gap += 1
            top.append(
                {
                    "hyper": mapping.hyperliquid,
                    "stock": mapping.eodhd_symbol,
                    "gap": gap,
                    "direction": direction,
                    "hyper_age_ms": hyper_age_ms,
                    "stock_age_ms": stock_age_ms,
                }
            )
        top.sort(key=lambda item: item["gap"], reverse=True)
        best = top[0] if top else None
        return {
            "entry_window": _is_entry_window(),
            "positions": len(self.positions),
            "opening_symbols": len(self.opening_symbols),
            "missing_hyper": missing_hyper,
            "missing_stock": missing_stock,
            "stale_hyper": stale_hyper,
            "stale_stock": stale_stock,
            "pre_entry_hyper": pre_entry_hyper,
            "pre_entry_stock": pre_entry_stock,
            "valid_pairs": valid_pairs,
            "above_entry_gap": above_entry_gap,
            "best_gap": best["gap"] if best else None,
            "best_hyper": best["hyper"] if best else None,
            "best_stock": best["stock"] if best else None,
            "best_direction": best["direction"] if best else None,
            "top_gaps": top[:3],
            "min_entry_gap": self.config.min_entry_gap,
            "entry_start_ms": entry_start_ms,
        }

    async def session_shutdown_monitor(self) -> None:
        while True:
            await asyncio.sleep(1)
            if datetime.now(ET).time() < ENTRY_END:
                continue
            async with self.lock:
                can_stop = (
                    not self.positions
                    and not self.opening_symbols
                    and not self.closing_symbols
                )
            if can_stop:
                self.audit.write("premarket_session_finished")
                return

    def _prepare_exit_batch(self, now_ms: int) -> list[tuple[str, LivePosition, Quote, Quote]]:
        to_close: list[tuple[str, LivePosition, Quote, Quote]] = []
        for hyper_symbol, position in self.positions.items():
            if hyper_symbol in self.closing_symbols:
                continue
            latest_hyper = self.hyper_quotes.get(hyper_symbol)
            latest_stock = self.stock_quotes.get(position.candidate.mapping.eodhd_symbol)
            if latest_hyper is None or latest_stock is None:
                continue
            if self.trading_halted:
                self.audit.write("forced_close_daily_loss_halt", hyper_symbol=hyper_symbol)
                to_close.append((hyper_symbol, position, latest_stock, latest_hyper))
                self.closing_symbols.add(hyper_symbol)
                continue
            hyper_age_ms = now_ms - latest_hyper.provider_ts
            stock_age_ms = now_ms - latest_stock.provider_ts
            if hyper_age_ms > self.config.max_quote_age_ms or stock_age_ms > self.config.max_quote_age_ms:
                self.audit.write(
                    "forced_close_stale_quote",
                    hyper_symbol=hyper_symbol,
                    hyper_age_ms=hyper_age_ms,
                    stock_age_ms=stock_age_ms,
                )
                to_close.append((hyper_symbol, position, latest_stock, latest_hyper))
                self.closing_symbols.add(hyper_symbol)
                continue
            gap = _directional_gap(position.candidate.direction, latest_hyper, latest_stock)
            if gap <= self.config.exit_gap or not _is_entry_window():
                to_close.append((hyper_symbol, position, latest_stock, latest_hyper))
                self.closing_symbols.add(hyper_symbol)
        return to_close

    async def _execute_exit_batch(
        self,
        to_close: list[tuple[str, LivePosition, Quote, Quote]],
    ) -> None:
        for hyper_symbol, position, stock_quote, hyper_quote in to_close:
            try:
                close_result = await self.execution.close_position(
                    position,
                    latest_stock=stock_quote,
                    latest_hyper=hyper_quote,
                )
                pnl = estimate_position_pnl(
                    position.candidate.direction,
                    position.stock_entry,
                    position.hyper_entry,
                    close_result.stock_order,
                    close_result.hyper_order,
                )
                async with self.lock:
                    self._apply_realized_pnl(pnl)
                    self.positions.pop(hyper_symbol, None)
                    self.closing_symbols.discard(hyper_symbol)
                    self.cooldowns[hyper_symbol] = (
                        time.time() + self.config.cooldown_after_close_seconds
                    )
            except ClosePositionError as exc:
                partial_pnl = estimate_position_pnl(
                    position.candidate.direction,
                    position.stock_entry,
                    position.hyper_entry,
                    exc.stock_result,
                    exc.hyper_result,
                )
                async with self.lock:
                    if partial_pnl:
                        self._apply_realized_pnl(partial_pnl)
                    self.closing_symbols.discard(hyper_symbol)
                    self.audit.write(
                        "close_position_failed",
                        hyper_symbol=hyper_symbol,
                        error=str(exc),
                        partial_realized_pnl_usd=partial_pnl,
                    )
            except Exception as exc:
                async with self.lock:
                    self.closing_symbols.discard(hyper_symbol)
                    self.audit.write(
                        "close_position_failed",
                        hyper_symbol=hyper_symbol,
                        error=str(exc),
                    )

    async def _evaluate_exits(self, now_ms: int) -> None:
        to_close = self._prepare_exit_batch(now_ms)
        if to_close:
            await self._execute_exit_batch(to_close)

    async def _open_sweep_position(self, candidate: Candidate) -> LivePosition:
        remaining_notional = candidate.planned_hyper_notional
        position: LivePosition | None = None
        current = candidate
        max_attempts = self.config.sweep_max_attempts_per_symbol
        for attempt in range(1, max_attempts + 1):
            if current.entry_gap <= self.config.sweep_target_gap:
                break
            try:
                child = await self.execution.open_position(current)
            except OpenPositionError as exc:
                self.audit.write(
                    "sweep_attempt_unfilled",
                    hyper_symbol=candidate.mapping.hyperliquid,
                    stock_symbol=candidate.mapping.eodhd_symbol,
                    attempt=attempt,
                    entry_gap=current.entry_gap,
                    sweep_target_gap=self.config.sweep_target_gap,
                    remaining_notional=remaining_notional,
                    stock_order=exc.stock_result.__dict__,
                    hyper_order=exc.hyper_result.__dict__,
                    has_filled_exposure=exc.has_filled_exposure,
                )
                if exc.has_filled_exposure:
                    raise
                await asyncio.sleep(RAPID_SCAN_INTERVAL_SECONDS)
                latest = self._latest_sweep_candidate(candidate, remaining_notional)
                if latest is None:
                    break
                current = latest
                continue
            position = _merge_positions(position, child)
            filled_notional = min(
                child.stock_entry.avg_price * child.stock_entry.filled_qty,
                child.hyper_entry.avg_price * child.hyper_entry.filled_qty,
            )
            remaining_notional = max(remaining_notional - filled_notional, 0.0)
            self.audit.write(
                "sweep_attempt_filled",
                hyper_symbol=candidate.mapping.hyperliquid,
                stock_symbol=candidate.mapping.eodhd_symbol,
                attempt=attempt,
                entry_gap=current.entry_gap,
                sweep_target_gap=self.config.sweep_target_gap,
                filled_notional=filled_notional,
                remaining_notional=remaining_notional,
            )
            if remaining_notional <= 0:
                break
            await asyncio.sleep(RAPID_SCAN_INTERVAL_SECONDS)
            latest = self._latest_sweep_candidate(candidate, remaining_notional)
            if latest is None:
                break
            current = latest
        if position is None:
            raise RuntimeError(
                f"sweep did not open any position for {candidate.mapping.hyperliquid}"
            )
        return position

    def _latest_sweep_candidate(
        self,
        original: Candidate,
        remaining_notional: float,
    ) -> Candidate | None:
        latest_hyper = self.hyper_quotes.get(original.mapping.hyperliquid)
        latest_stock = self.stock_quotes.get(original.mapping.eodhd_symbol)
        if latest_hyper is None or latest_stock is None:
            return None
        entry_start_ms = getattr(self, "entry_start_ms", 0)
        if not _quote_received_after_entry_start(latest_hyper, entry_start_ms):
            return None
        if not _quote_received_after_entry_start(latest_stock, entry_start_ms):
            return None
        candidate = build_candidate(
            mapping=original.mapping,
            hyper_quote=latest_hyper,
            stock_quote=latest_stock,
            now_ms=_now_ms(),
            max_quote_age_ms=self.config.max_quote_age_ms,
            cost_model=self.cost_model,
            min_entry_gap=self.config.sweep_target_gap,
            hyper_notional_cap_usd=remaining_notional,
        )
        if candidate is None or candidate.direction != original.direction:
            return None
        return candidate

    async def _refresh_hyper_notional_cap(self) -> None:
        configured_cap = self._configured_hyper_total_notional_cap()
        try:
            broker_cap = await self.hyper_broker.available_notional_usd()
        except Exception as exc:
            self.audit.write("hyper_budget_refresh_failed", error=str(exc))
            broker_cap = None
        if broker_cap is None:
            total_cap = configured_cap
        else:
            total_cap = min(configured_cap, broker_cap * self.config.hyper_cap_safety_factor)
        self.hyper_total_notional_cap_usd = max(total_cap, 0.0)

    def _configured_hyper_total_notional_cap(self) -> float:
        if (
            self.config.hyper_notional_mode == "MARGIN_LEVERAGE"
            and self.config.hyper_margin_per_leg_usd is not None
        ):
            per_leg = self.config.hyper_margin_per_leg_usd * self.config.hyper_leverage
        else:
            per_leg = self.config.notional_per_leg_usd
        return per_leg * self.config.max_open_pairs

    def _hyper_notional_cap_per_slot(self, available_slots: int) -> float | None:
        if available_slots <= 0:
            return None
        total_cap = getattr(self, "hyper_total_notional_cap_usd", None)
        if total_cap is None:
            total_cap = self._configured_hyper_total_notional_cap()
        used_notional = sum(
            position.hyper_qty * position.hyper_entry.avg_price
            for position in self.positions.values()
        )
        remaining_cap = max(total_cap - used_notional, 0.0)
        return remaining_cap / available_slots

    def _apply_realized_pnl(self, pnl_usd: float) -> None:
        self.daily_realized_pnl_usd += pnl_usd
        self.audit.write(
            "realized_pnl_updated",
            pnl_usd=pnl_usd,
            daily_realized_pnl_usd=self.daily_realized_pnl_usd,
        )
        if (
            not self.trading_halted
            and self.daily_realized_pnl_usd <= -self.config.max_daily_loss_usd
        ):
            self.trading_halted = True
            self.audit.write(
                "daily_loss_halt_triggered",
                daily_realized_pnl_usd=self.daily_realized_pnl_usd,
                max_daily_loss_usd=self.config.max_daily_loss_usd,
            )

    async def _shortable_map(self, candidates) -> dict[str, bool]:
        result: dict[str, bool] = {}
        async with self.lock:
            for candidate in candidates:
                if not candidate.requires_stock_short:
                    continue
                cached_qty = self.shortable_cache.get(candidate.mapping.eodhd_symbol, 0.0)
                result[candidate.mapping.eodhd_symbol] = cached_qty >= candidate.stock_qty
        return result

    async def shortable_refresh_monitor(self) -> None:
        while True:
            await self._refresh_shortable_cache()
            sleep_seconds = self._shortable_refresh_sleep_seconds()
            self.audit.write(
                "shortable_cache_refreshed",
                cached=len(self.shortable_cache),
                next_refresh_seconds=sleep_seconds,
            )
            await asyncio.sleep(sleep_seconds)

    def _shortable_refresh_sleep_seconds(self) -> float:
        if len(self.shortable_cache) < len(self.mappings):
            return SHORTABLE_INCOMPLETE_RETRY_SECONDS
        return SHORTABLE_REFRESH_SECONDS

    async def _refresh_shortable_cache(self) -> None:
        max_shortable_qty = getattr(self.stock_broker, "max_shortable_qty", None)
        if max_shortable_qty is None:
            return
        for mapping in self.mappings:
            async with self.lock:
                reference_price = self._shortable_reference_price(mapping)
            if reference_price is None or reference_price <= 0:
                # No reference price yet (feed not warm); skip without burning the
                # throttle budget so warm symbols fill back-to-back once quotes arrive.
                continue
            qty = await max_shortable_qty(mapping.eodhd_symbol, reference_price)
            async with self.lock:
                self.shortable_cache[mapping.eodhd_symbol] = qty
            # Spaced out to stay under Futu's acctradinginfo_query 10-per-30s limit.
            await asyncio.sleep(SHORTABLE_QUERY_SPACING_S)

    def _shortable_reference_price(self, mapping) -> float | None:
        stock = self.stock_quotes.get(mapping.eodhd_symbol)
        if stock is not None and stock.valid():
            return stock.mid
        hyper = self.hyper_quotes.get(mapping.hyperliquid)
        if hyper is not None and hyper.valid():
            return hyper.mid
        return None

    async def _wait_until_scan_start(self) -> bool:
        while True:
            now = datetime.now(ET)
            if not _is_us_equity_market_day(now):
                self.audit.write("not_us_equity_market_day_exit", now_et=now.isoformat())
                return False
            if now.time() >= ENTRY_END:
                self.audit.write(
                    "entry_window_missed_exit",
                    now_et=now.isoformat(),
                    entry_end_et=ENTRY_END.isoformat(),
                )
                return False
            if SCAN_START <= now.time() < ENTRY_END:
                return True
            await asyncio.sleep(_seconds_until_today(now, SCAN_START, max_sleep_seconds=30))

    async def _close_brokers(self) -> None:
        close = getattr(self.stock_broker, "close", None)
        if close is None:
            return
        try:
            await close()
        except Exception as exc:
            self.audit.write("broker_close_failed", broker="futu", error=str(exc))


async def run_live(config: LiveTraderConfig) -> None:
    audit = AuditLogger()
    if not await _wait_until_prewarm_start(audit):
        return
    await LiveApp(config, audit=audit).run()


async def _wait_until_prewarm_start(audit: AuditLogger) -> bool:
    while True:
        now = datetime.now(ET)
        if not _is_us_equity_market_day(now):
            audit.write("not_us_equity_market_day_exit", now_et=now.isoformat())
            return False
        if now.time() >= ENTRY_END:
            audit.write(
                "entry_window_missed_exit",
                now_et=now.isoformat(),
                entry_end_et=ENTRY_END.isoformat(),
            )
            return False
        if now.time() >= PREWARM_START:
            return True
        audit.write(
            "waiting_for_prewarm_window",
            now_et=now.isoformat(),
            prewarm_start_et=PREWARM_START.isoformat(),
        )
        await asyncio.sleep(_seconds_until_today(now, PREWARM_START, max_sleep_seconds=60))


def _directional_gap(direction: str, hyper: Quote, stock: Quote) -> float:
    avg_mid = (hyper.mid + stock.mid) / 2
    if avg_mid <= 0:
        return 0.0
    if direction == "long_stock_short_hyperliquid":
        return (hyper.bid - stock.ask) / avg_mid
    if direction == "long_hyperliquid_short_stock":
        return (stock.bid - hyper.ask) / avg_mid
    return 0.0


def _best_gap(hyper: Quote, stock: Quote) -> tuple[float, str]:
    avg_mid = (hyper.mid + stock.mid) / 2
    if avg_mid <= 0:
        return 0.0, "none"
    if hyper.bid > stock.ask:
        return (hyper.bid - stock.ask) / avg_mid, "long_stock_short_hyperliquid"
    if stock.bid > hyper.ask:
        return (stock.bid - hyper.ask) / avg_mid, "long_hyperliquid_short_stock"
    return 0.0, "none"


def _merge_positions(existing: LivePosition | None, new: LivePosition) -> LivePosition:
    if existing is None:
        return new
    return LivePosition(
        candidate=existing.candidate,
        status=PositionStatus.OPEN,
        stock_qty=existing.stock_qty + new.stock_qty,
        hyper_qty=existing.hyper_qty + new.hyper_qty,
        stock_entry=_merge_order_results(existing.stock_entry, new.stock_entry),
        hyper_entry=_merge_order_results(existing.hyper_entry, new.hyper_entry),
    )


def _merge_order_results(first: OrderResult, second: OrderResult) -> OrderResult:
    filled_qty = first.filled_qty + second.filled_qty
    requested_qty = first.requested_qty + second.requested_qty
    avg_price = 0.0
    if filled_qty > 0:
        avg_price = (
            first.avg_price * first.filled_qty + second.avg_price * second.filled_qty
        ) / filled_qty
    order_ids = ",".join(item for item in (first.order_id, second.order_id) if item)
    return OrderResult(
        venue=first.venue,
        symbol=first.symbol,
        side=first.side,
        requested_qty=requested_qty,
        filled_qty=filled_qty,
        avg_price=avg_price,
        order_id=order_ids or None,
        success=first.success and second.success,
        message="; ".join(item for item in (first.message, second.message) if item),
    )


def _is_entry_window() -> bool:
    now = datetime.now(ET)
    return _is_us_equity_market_day(now) and ENTRY_START <= now.time() < ENTRY_END


def _is_us_equity_market_day(now: datetime | None = None) -> bool:
    now = now or datetime.now(ET)
    return now.weekday() < 5 and now.date() not in US_EQUITY_MARKET_HOLIDAYS


def _entry_start_ms_today(now: datetime | None = None) -> int:
    now = now or datetime.now(ET)
    start = datetime.combine(now.date(), ENTRY_START, tzinfo=ET)
    return int(start.timestamp() * 1000)


def _quote_received_after_entry_start(quote: Quote, entry_start_ms: int) -> bool:
    if entry_start_ms <= 0:
        return True
    return quote.recv_ts >= entry_start_ms and quote.provider_ts >= entry_start_ms


def _seconds_until_today(
    now: datetime,
    target: dt_time,
    *,
    max_sleep_seconds: int,
) -> float:
    target_dt = datetime.combine(now.date(), target, tzinfo=ET)
    return max(min((target_dt - now).total_seconds(), max_sleep_seconds), 1.0)


def _now_ms() -> int:
    return int(time.time() * 1000)


if __name__ == "__main__":
    raise SystemExit(main())
