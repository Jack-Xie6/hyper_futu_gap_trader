from __future__ import annotations

import asyncio
import inspect
import threading
import time
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

from hyper_futu_gap_trader.execution import OrderResult


class FutuTradeAdapter:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        acc_id: int,
        unlock_password: str,
        trd_env: str,
        skip_unlock: bool = False,
    ) -> None:
        from futu import RET_OK, OpenSecTradeContext, TradeOrderHandlerBase, TrdEnv, TrdMarket

        self.host = host
        self.port = port
        self.acc_id = acc_id
        self.unlock_password = unlock_password
        self.skip_unlock = skip_unlock
        self.trd_env = getattr(TrdEnv, trd_env)
        self.ctx = OpenSecTradeContext(filter_trdmarket=TrdMarket.US, host=host, port=port)
        self._place_order_signature = inspect.signature(self.ctx.place_order)
        self._order_list_query_signature = inspect.signature(self.ctx.order_list_query)
        self._modify_order_signature = inspect.signature(self.ctx.modify_order)
        self._acctradinginfo_query_signature = (
            inspect.signature(self.ctx.acctradinginfo_query)
            if hasattr(self.ctx, "acctradinginfo_query")
            else None
        )
        self._order_updates: dict[str, tuple[float, float, str]] = {}
        self._order_updates_lock = threading.Lock()

        adapter = self

        class OrderUpdateHandler(TradeOrderHandlerBase):
            def on_recv_rsp(self, rsp_pb: Any) -> tuple[int, Any]:
                ret, content = super().on_recv_rsp(rsp_pb)
                if ret != RET_OK:
                    return ret, content
                adapter._record_order_update(content)
                return ret, content

        self.ctx.set_handler(OrderUpdateHandler())
        self.ctx.start()

    async def connect(self) -> None:
        if self.trd_env == "SIMULATE" or self.skip_unlock:
            return
        ret, data = await asyncio.to_thread(self.ctx.unlock_trade, self.unlock_password)
        if ret != 0:
            message = str(data)
            if (
                "GUI版本OpenD已屏蔽解锁接口" in message
                or "GUI version of OpenD has disabled the unlock interface" in message
            ):
                return
            raise RuntimeError(f"Futu unlock_trade failed: {data}")

    async def close(self) -> None:
        await asyncio.to_thread(self.ctx.close)

    async def is_shortable(self, stock_symbol: str, qty: float, reference_price: float) -> bool:
        max_short_qty = await self.max_shortable_qty(stock_symbol, reference_price)
        return max_short_qty >= qty

    async def max_shortable_qty(self, stock_symbol: str, reference_price: float) -> float:
        code = self._code(stock_symbol)
        try:
            return await asyncio.to_thread(self._max_shortable_qty, code, reference_price)
        except Exception:
            return 0.0

    async def buy_stock(self, stock_symbol: str, qty: float, limit_price: float) -> OrderResult:
        return await self._place(stock_symbol, "buy", qty, limit_price)

    async def sell_stock(self, stock_symbol: str, qty: float, limit_price: float) -> OrderResult:
        return await self._place(stock_symbol, "sell", qty, limit_price)

    async def short_stock(self, stock_symbol: str, qty: float, limit_price: float) -> OrderResult:
        return await self._place(stock_symbol, "sell_short", qty, limit_price)

    def _max_shortable_qty(self, code: str, reference_price: float) -> float:
        from futu import OrderType

        if not hasattr(self.ctx, "acctradinginfo_query"):
            return 0.0
        kwargs: dict[str, Any] = {
            "order_type": OrderType.NORMAL,
            "code": code,
            "price": reference_price,
            "trd_env": self.trd_env,
            "acc_id": self.acc_id,
        }
        signature = getattr(self, "_acctradinginfo_query_signature", None)
        if signature is None:
            signature = inspect.signature(self.ctx.acctradinginfo_query)
        if "session" in signature.parameters:
            session = self._extended_session()
            if session is not None:
                kwargs["session"] = session
        accepts_kwargs = any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in signature.parameters.values()
        )
        if not accepts_kwargs:
            kwargs = {key: value for key, value in kwargs.items() if key in signature.parameters}
        ret, data = self.ctx.acctradinginfo_query(**kwargs)
        if ret != 0:
            return 0.0
        if data is None or len(data) == 0:
            return 0.0
        row = data.iloc[0] if hasattr(data, "iloc") else data[0]
        for key in ("max_sell_short", "max_sell_short_qty", "max_short_sell_qty"):
            if key in row and row[key] is not None:
                return float(row[key])
        return 0.0

    async def _place(
        self,
        stock_symbol: str,
        side: str,
        qty: float,
        limit_price: float,
    ) -> OrderResult:
        return await asyncio.to_thread(self._place_sync, stock_symbol, side, qty, limit_price)

    def _place_sync(
        self,
        stock_symbol: str,
        side: str,
        qty: float,
        limit_price: float,
    ) -> OrderResult:
        from futu import OrderType, TrdSide

        code = self._code(stock_symbol)
        trd_side = self._trd_side(TrdSide, side)
        kwargs: dict[str, Any] = {
            "price": _round_stock_price(limit_price, side),
            "qty": int(qty),
            "code": code,
            "trd_side": trd_side,
            "order_type": OrderType.NORMAL,
            "trd_env": self.trd_env,
            "acc_id": self.acc_id,
        }
        signature = self._place_order_signature
        if "remark" in signature.parameters:
            kwargs["remark"] = "hyper_futu_gap_trader"
        if "session" in signature.parameters:
            session = self._extended_session()
            if session is not None:
                kwargs["session"] = session
        if "fill_outside_rth" in signature.parameters:
            kwargs["fill_outside_rth"] = True
        ret, data = self.ctx.place_order(**kwargs)
        if ret != 0:
            return OrderResult(
                venue="futu",
                symbol=stock_symbol,
                side=side,
                requested_qty=float(kwargs["qty"]),
                filled_qty=0.0,
                avg_price=0.0,
                order_id=None,
                success=False,
                message=str(data),
            )
        row = data.iloc[0] if hasattr(data, "iloc") and len(data) else {}
        order_id = str(row.get("order_id") or row.get("orderID") or "")
        if not order_id:
            return OrderResult(
                venue="futu",
                symbol=stock_symbol,
                side=side,
                requested_qty=float(kwargs["qty"]),
                filled_qty=0.0,
                avg_price=0.0,
                order_id=None,
                success=False,
                message=f"Futu accepted order without order_id: {data}",
            )
        filled_qty, avg_price, status_text = self._wait_for_fill(
            order_id=order_id,
            requested_qty=float(kwargs["qty"]),
        )
        return OrderResult(
            venue="futu",
            symbol=stock_symbol,
            side=side,
            requested_qty=float(kwargs["qty"]),
            filled_qty=filled_qty,
            avg_price=avg_price,
            order_id=order_id,
            success=filled_qty >= float(kwargs["qty"]) * 0.999,
            message=status_text,
        )

    def _wait_for_fill(
        self,
        *,
        order_id: str,
        requested_qty: float,
        timeout_seconds: float = 8.0,
        fast_poll_seconds: float = 1.5,
        fast_poll_interval_seconds: float = 0.05,
        slow_poll_interval_seconds: float = 0.25,
    ) -> tuple[float, float, str]:
        if not hasattr(self.ctx, "order_list_query"):
            return 0.0, 0.0, "Futu order_list_query unavailable"
        started_at = time.monotonic()
        deadline = started_at + timeout_seconds
        last_status = ""
        last_filled_qty = 0.0
        last_avg_price = 0.0
        while time.monotonic() < deadline:
            kwargs: dict[str, Any] = {
                "trd_env": self.trd_env,
                "acc_id": self.acc_id,
            }
            signature = getattr(self, "_order_list_query_signature", None)
            if signature is None:
                signature = inspect.signature(self.ctx.order_list_query)
            if "order_id" in signature.parameters:
                kwargs["order_id"] = order_id
            cached = self._cached_order_update(order_id)
            if cached is not None:
                last_filled_qty, last_avg_price, last_status = cached
                if last_filled_qty >= requested_qty * 0.999:
                    return last_filled_qty, last_avg_price, f"{last_status}; source=push"
                if any(
                    token in last_status.upper()
                    for token in ("CANCELLED", "FAILED", "DISABLED", "DELETED")
                ):
                    return last_filled_qty, last_avg_price, f"{last_status}; source=push"
            ret, data = self.ctx.order_list_query(**kwargs)
            if ret == 0 and data is not None and len(data) > 0:
                row = data.iloc[0] if hasattr(data, "iloc") else data[0]
                last_filled_qty = _row_float(row, "dealt_qty", "filled_qty", "qty_filled")
                last_avg_price = _row_float(row, "dealt_avg_price", "avg_price", "avg_px")
                last_status = str(row.get("order_status", row.get("status", "")))
                if last_filled_qty >= requested_qty * 0.999:
                    return last_filled_qty, last_avg_price, last_status
                if any(
                    token in last_status.upper()
                    for token in ("CANCELLED", "FAILED", "DISABLED", "DELETED")
                ):
                    return last_filled_qty, last_avg_price, last_status
            elapsed = time.monotonic() - started_at
            if elapsed < fast_poll_seconds:
                time.sleep(fast_poll_interval_seconds)
            else:
                time.sleep(slow_poll_interval_seconds)
        cancel_message = self._cancel_order(order_id=order_id, qty=requested_qty)
        return (
            last_filled_qty,
            last_avg_price,
            f"timeout waiting for fill; last_status={last_status}; {cancel_message}",
        )

    def _record_order_update(self, data: Any) -> None:
        if data is None:
            return
        try:
            row = data.iloc[0] if hasattr(data, "iloc") and len(data) else data[0]
        except (IndexError, KeyError, TypeError):
            return
        order_id = str(row.get("order_id") or row.get("orderID") or "")
        if not order_id:
            return
        filled_qty = _row_float(row, "dealt_qty", "filled_qty", "qty_filled")
        avg_price = _row_float(row, "dealt_avg_price", "avg_price", "avg_px")
        status_text = str(row.get("order_status", row.get("status", "")))
        with self._order_updates_lock:
            self._order_updates[order_id] = (filled_qty, avg_price, status_text)

    def _cached_order_update(self, order_id: str) -> tuple[float, float, str] | None:
        lock = getattr(self, "_order_updates_lock", None)
        updates = getattr(self, "_order_updates", None)
        if lock is None or updates is None:
            return None
        with lock:
            return updates.get(order_id)

    def _cancel_order(self, *, order_id: str, qty: float) -> str:
        from futu import ModifyOrderOp

        if not hasattr(self.ctx, "modify_order"):
            return "cancel_unavailable"
        kwargs: dict[str, Any] = {
            "modify_order_op": ModifyOrderOp.CANCEL,
            "order_id": order_id,
            "qty": qty,
            "price": 0,
            "trd_env": self.trd_env,
            "acc_id": self.acc_id,
        }
        signature = getattr(self, "_modify_order_signature", None)
        if signature is None:
            signature = inspect.signature(self.ctx.modify_order)
        accepts_kwargs = any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in signature.parameters.values()
        )
        if not accepts_kwargs:
            kwargs = {key: value for key, value in kwargs.items() if key in signature.parameters}
        ret, data = self.ctx.modify_order(**kwargs)
        if ret != 0:
            return f"cancel_failed={data}"
        return "cancel_submitted"

    def _trd_side(self, trd_side_enum: Any, side: str) -> Any:
        if side == "buy":
            return trd_side_enum.BUY
        if side == "sell":
            return trd_side_enum.SELL
        if side == "sell_short":
            # Futu's US stock API opens a short with a normal SELL when there are
            # no long holdings. Some OpenD/API versions reject SELL_SHORT outright.
            return trd_side_enum.SELL
        raise ValueError(f"unsupported stock side: {side}")

    def _extended_session(self) -> Any | None:
        try:
            from futu import Session
        except ImportError:
            return None
        for name in ("ALL", "EXTENDED", "ETH"):
            value = getattr(Session, name, None)
            if value is not None:
                return value
        return None

    def _code(self, stock_symbol: str) -> str:
        symbol = stock_symbol.removeprefix("US.")
        return f"US.{symbol}"


def _round_stock_price(price: float, side: str) -> float:
    if price <= 0:
        raise ValueError("price must be positive")
    rounding = ROUND_CEILING if side == "buy" else ROUND_FLOOR
    rounded = Decimal(str(price)).quantize(Decimal("0.01"), rounding=rounding)
    return max(float(rounded), 0.01)


def _row_float(row: Any, *keys: str) -> float:
    for key in keys:
        if key in row and row[key] is not None:
            try:
                return float(row[key])
            except ValueError:
                return 0.0
    return 0.0
