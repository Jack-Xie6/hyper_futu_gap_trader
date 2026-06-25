from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Awaitable, Callable
from urllib.parse import quote

from hyper_futu_gap_trader.mappings import MarketMapping
from hyper_futu_gap_trader.strategy import Quote

QuoteHandler = Callable[[Quote], Awaitable[None]]


class EodhdQuoteStream:
    def __init__(self, *, token: str, mappings: tuple[MarketMapping, ...]) -> None:
        self.token = token
        self.symbols = ",".join(mapping.eodhd_symbol for mapping in mappings)
        self._last_error_log_at = 0.0

    async def run(self, on_quote: QuoteHandler) -> None:
        import websockets

        url = f"wss://ws.eodhistoricaldata.com/ws/us-quote?api_token={quote(self.token)}"
        while True:
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as websocket:
                    await websocket.send(
                        json.dumps({"action": "subscribe", "symbols": self.symbols})
                    )
                    async for message in websocket:
                        quote_event = self._normalize(json.loads(_message_to_text(message)))
                        if quote_event is not None:
                            await on_quote(quote_event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._log_error(f"EODHD quote websocket exception: {exc}")
                await asyncio.sleep(2)

    def _normalize(self, payload: dict) -> Quote | None:
        if "status_code" in payload or "message" in payload:
            return None
        bid = _to_float(payload.get("bp"))
        ask = _to_float(payload.get("ap"))
        symbol = payload.get("s")
        provider_ts = payload.get("t")
        if bid is None or ask is None or symbol is None or provider_ts is None or ask <= bid:
            return None
        return Quote(
            symbol=str(symbol),
            bid=bid,
            ask=ask,
            provider_ts=_to_ms(provider_ts),
            recv_ts=_now_ms(),
        )

    def _log_error(self, message: str) -> None:
        now = time.monotonic()
        if now - self._last_error_log_at < 30:
            return
        self._last_error_log_at = now
        print(message, file=sys.stderr, flush=True)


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


def _to_ms(value: object) -> int:
    ts = int(value)
    if ts < 1_000_000_000_000:
        ts *= 1000
    return ts


def _now_ms() -> int:
    return int(time.time() * 1000)
