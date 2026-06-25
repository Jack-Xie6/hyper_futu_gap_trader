from __future__ import annotations

import asyncio
import inspect
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from hyper_futu_gap_trader.mappings import MarketMapping
from hyper_futu_gap_trader.strategy import Quote

QuoteHandler = Callable[[Quote], Awaitable[None]]


class FutuQuotePollStream:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        mappings: tuple[MarketMapping, ...],
        poll_interval_seconds: float = 1.0,
    ) -> None:
        self.host = host
        self.port = port
        self.mappings = mappings
        self.poll_interval_seconds = poll_interval_seconds
        self.codes = [mapping.futu_code for mapping in mappings]
        self.symbol_by_code = {mapping.futu_code: mapping.eodhd_symbol for mapping in mappings}
        self._last_error_log_at = 0.0
        self._last_quote: dict[str, tuple[float, float]] = {}

    async def run(self, on_quote: QuoteHandler) -> None:
        while True:
            ctx = None
            try:
                from futu import RET_OK, OpenQuoteContext

                ctx = OpenQuoteContext(host=self.host, port=self.port)
                while True:
                    ret, data = await asyncio.to_thread(ctx.get_market_snapshot, self.codes)
                    if ret == RET_OK:
                        now_ms = _now_ms()
                        for _, row in data.iterrows():
                            quote = self._normalize(row, now_ms)
                            if quote is None:
                                continue
                            # Skip unchanged books so a stalled snapshot does not keep
                            # refreshing provider_ts and masking a frozen feed.
                            if self._last_quote.get(quote.symbol) == (quote.bid, quote.ask):
                                continue
                            self._last_quote[quote.symbol] = (quote.bid, quote.ask)
                            await on_quote(quote)
                    else:
                        self._log_error(f"Futu quote snapshot failed: {data}")
                        await asyncio.sleep(max(self.poll_interval_seconds, 1.0))
                        continue
                    await asyncio.sleep(self.poll_interval_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._log_error(f"Futu quote poller exception: {exc}")
                await asyncio.sleep(1)
            finally:
                if ctx is not None:
                    await asyncio.to_thread(ctx.close)

    def _normalize(self, row: object, now_ms: int) -> Quote | None:
        try:
            symbol = self.symbol_by_code[str(row["code"])]
            bid = float(row["bid_price"])
            ask = float(row["ask_price"])
        except (KeyError, TypeError, ValueError):
            return None
        if bid <= 0 or ask <= bid:
            return None
        return Quote(
            symbol=symbol,
            bid=bid,
            ask=ask,
            provider_ts=now_ms,
            recv_ts=now_ms,
        )

    def _log_error(self, message: str) -> None:
        now = time.monotonic()
        if now - self._last_error_log_at < 30:
            return
        self._last_error_log_at = now
        print(message, file=sys.stderr, flush=True)


class FutuOrderBookStream:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        mappings: tuple[MarketMapping, ...],
    ) -> None:
        self.host = host
        self.port = port
        self.mappings = mappings
        self.codes = [mapping.futu_code for mapping in mappings]
        self.symbol_by_code = {mapping.futu_code: mapping.eodhd_symbol for mapping in mappings}
        self._last_error_log_at = 0.0

    async def run(self, on_quote: QuoteHandler) -> None:
        while True:
            ctx = None
            try:
                from futu import RET_OK, OpenQuoteContext, OrderBookHandlerBase, SubType

                loop = asyncio.get_running_loop()
                queue: asyncio.Queue[Quote] = asyncio.Queue(maxsize=1000)
                symbol_by_code = self.symbol_by_code

                class OrderBookHandler(OrderBookHandlerBase):
                    def on_recv_rsp(
                        self,
                        rsp_pb: Any,
                        *,
                        loop: asyncio.AbstractEventLoop = loop,
                        queue: asyncio.Queue[Quote] = queue,
                        symbol_by_code: dict[str, str] = symbol_by_code,
                    ) -> tuple[int, Any]:
                        ret, content = super().on_recv_rsp(rsp_pb)
                        if ret != RET_OK:
                            return ret, content
                        quote = _normalize_order_book(content, symbol_by_code, _now_ms())
                        if quote is not None:
                            loop.call_soon_threadsafe(_put_latest, queue, quote)
                        return ret, content

                ctx = OpenQuoteContext(host=self.host, port=self.port)
                ctx.set_handler(OrderBookHandler())
                ctx.start()
                ret, data = await asyncio.to_thread(
                    ctx.subscribe,
                    **_order_book_subscribe_kwargs(ctx, self.codes, SubType),
                )
                if ret != RET_OK:
                    self._log_error(f"Futu order book subscribe failed: {data}")
                    await asyncio.sleep(2)
                    continue
                while True:
                    await on_quote(await queue.get())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._log_error(f"Futu order book stream exception: {exc}")
                await asyncio.sleep(1)
            finally:
                if ctx is not None:
                    await asyncio.to_thread(ctx.close)

    def _log_error(self, message: str) -> None:
        now = time.monotonic()
        if now - self._last_error_log_at < 30:
            return
        self._last_error_log_at = now
        print(message, file=sys.stderr, flush=True)


def _normalize_order_book(
    content: Mapping[str, Any],
    symbol_by_code: Mapping[str, str],
    now_ms: int,
) -> Quote | None:
    try:
        symbol = symbol_by_code[str(content["code"])]
        bids = content["Bid"]
        asks = content["Ask"]
        bid = float(bids[0][0])
        ask = float(asks[0][0])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if bid <= 0 or ask <= bid:
        return None
    return Quote(
        symbol=symbol,
        bid=bid,
        ask=ask,
        provider_ts=now_ms,
        recv_ts=now_ms,
    )


def _put_latest(queue: asyncio.Queue[Quote], quote: Quote) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    queue.put_nowait(quote)


def _order_book_subscribe_kwargs(ctx: Any, codes: list[str], subtype_enum: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "code_list": codes,
        "subtype_list": [subtype_enum.ORDER_BOOK],
        "is_first_push": True,
        "subscribe_push": True,
    }
    signature = inspect.signature(ctx.subscribe)
    if "extended_time" in signature.parameters:
        kwargs["extended_time"] = True
    if "session" in signature.parameters:
        session = _extended_session()
        if session is not None:
            kwargs["session"] = session
    accepts_kwargs = any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    )
    if accepts_kwargs:
        return kwargs
    return {key: value for key, value in kwargs.items() if key in signature.parameters}


def _extended_session() -> Any | None:
    try:
        from futu import Session
    except ImportError:
        return None
    for name in ("ALL", "ETH"):
        value = getattr(Session, name, None)
        if value is not None:
            return value
    return None


def _now_ms() -> int:
    return int(time.time() * 1000)
