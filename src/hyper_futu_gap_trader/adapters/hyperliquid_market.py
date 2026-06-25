from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Awaitable, Callable

from hyperliquid.info import Info
from hyperliquid.utils import constants

from hyper_futu_gap_trader.mappings import MarketMapping
from hyper_futu_gap_trader.strategy import Quote

QuoteHandler = Callable[[Quote], Awaitable[None]]


class HyperliquidBboStream:
    def __init__(self, *, mappings: tuple[MarketMapping, ...]) -> None:
        self.mappings = mappings
        self._last_error_log_at = 0.0

    async def run(self, on_quote: QuoteHandler) -> None:
        import websockets

        while True:
            try:
                async with websockets.connect(
                    "wss://api.hyperliquid.xyz/ws",
                    ping_interval=20,
                    ping_timeout=20,
                ) as websocket:
                    for mapping in self.mappings:
                        await websocket.send(
                            json.dumps(
                                {
                                    "method": "subscribe",
                                    "subscription": {
                                        "type": "bbo",
                                        "coin": mapping.hyperliquid,
                                    },
                                }
                            )
                        )
                    async for message in websocket:
                        quote = self._normalize(json.loads(_message_to_text(message)))
                        if quote is not None:
                            await on_quote(quote)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._log_error(f"Hyperliquid BBO websocket exception: {exc}")
                await asyncio.sleep(2)

    def _normalize(self, payload: dict) -> Quote | None:
        if payload.get("channel") != "bbo":
            return None
        data = payload.get("data")
        if not isinstance(data, dict):
            return None
        bbo = data.get("bbo")
        if not isinstance(bbo, list) or len(bbo) < 2 or bbo[0] is None or bbo[1] is None:
            return None
        bid = _to_float(bbo[0].get("px"))
        ask = _to_float(bbo[1].get("px"))
        if bid is None or ask is None or ask <= bid:
            return None
        return Quote(
            symbol=str(data["coin"]),
            bid=bid,
            ask=ask,
            provider_ts=int(data["time"]),
            recv_ts=_now_ms(),
        )

    def _log_error(self, message: str) -> None:
        now = time.monotonic()
        if now - self._last_error_log_at < 30:
            return
        self._last_error_log_at = now
        print(message, file=sys.stderr, flush=True)


class HyperliquidBboPollStream:
    def __init__(
        self,
        *,
        mappings: tuple[MarketMapping, ...],
        poll_interval_seconds: float = 3.0,
        max_concurrent_requests: int = 5,
    ) -> None:
        self.mappings = mappings
        self.poll_interval_seconds = poll_interval_seconds
        self.max_concurrent_requests = max_concurrent_requests
        self.info = Info(
            constants.MAINNET_API_URL,
            skip_ws=True,
            perp_dexs=_perp_dexs_for(mappings),
        )
        self._last_error_log_at = 0.0

    async def run(self, on_quote: QuoteHandler) -> None:
        while True:
            try:
                quotes = await self._poll_once()
                for quote in quotes:
                    if quote is not None:
                        await on_quote(quote)
                await asyncio.sleep(self.poll_interval_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._log_error(f"Hyperliquid BBO poller exception: {exc}")
                await asyncio.sleep(1)

    def _log_error(self, message: str) -> None:
        now = time.monotonic()
        if now - self._last_error_log_at < 30:
            return
        self._last_error_log_at = now
        print(message, file=sys.stderr, flush=True)

    async def _poll_once(self) -> list[Quote | None]:
        semaphore = asyncio.Semaphore(self.max_concurrent_requests)

        async def fetch(mapping: MarketMapping) -> Quote | None:
            async with semaphore:
                snapshot = await asyncio.to_thread(self.info.l2_snapshot, mapping.hyperliquid)
                return _quote_from_l2_snapshot(mapping.hyperliquid, snapshot, _now_ms())

        return await asyncio.gather(*(fetch(mapping) for mapping in self.mappings))


def _quote_from_l2_snapshot(symbol: str, snapshot: dict, now_ms: int) -> Quote | None:
    levels = snapshot.get("levels") if isinstance(snapshot, dict) else None
    if not isinstance(levels, list) or len(levels) < 2:
        return None
    bids = levels[0]
    asks = levels[1]
    if not bids or not asks:
        return None
    try:
        bid = _to_float(bids[0].get("px"))
        ask = _to_float(asks[0].get("px"))
    except AttributeError:
        return None
    if bid is None or ask is None or ask <= bid:
        return None
    return Quote(
        symbol=symbol,
        bid=bid,
        ask=ask,
        provider_ts=now_ms,
        recv_ts=now_ms,
    )


def _perp_dexs_for(mappings: tuple[MarketMapping, ...]) -> list[str] | None:
    dexs: list[str] = []
    for mapping in mappings:
        dex = mapping.hyperliquid.split(":")[0] if ":" in mapping.hyperliquid else ""
        if dex and dex not in dexs:
            dexs.append(dex)
    if not dexs:
        return None
    return ["", *dexs]


def _message_to_text(message: object) -> str:
    if isinstance(message, bytes):
        return message.decode("utf-8")
    return str(message)


def _to_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    number = float(value)
    if number != number:
        return None
    return number


def _now_ms() -> int:
    return int(time.time() * 1000)
