from __future__ import annotations

import asyncio
import itertools
from collections.abc import Iterable
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal

from eth_account import Account
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info
from hyperliquid.utils import constants

from hyper_futu_gap_trader.execution import OrderResult


class SimulatedHyperliquidTradeAdapter:
    def __init__(self, *, leverage: int = 1) -> None:
        self._ids = itertools.count(1)
        self.leverage = leverage

    async def connect(self) -> None:
        return None

    async def available_notional_usd(self) -> float | None:
        return None

    async def buy_hyper(
        self, hyper_symbol: str, qty: float, limit_price: float, *, reduce_only: bool
    ) -> OrderResult:
        return self._fill(hyper_symbol, "buy", qty, limit_price, reduce_only=reduce_only)

    async def sell_hyper(
        self, hyper_symbol: str, qty: float, limit_price: float, *, reduce_only: bool
    ) -> OrderResult:
        return self._fill(hyper_symbol, "sell", qty, limit_price, reduce_only=reduce_only)

    def _fill(
        self,
        symbol: str,
        side: str,
        qty: float,
        limit_price: float,
        *,
        reduce_only: bool,
    ) -> OrderResult:
        if qty <= 0:
            raise ValueError("qty must be positive")
        if limit_price <= 0:
            raise ValueError("limit_price must be positive")
        return OrderResult(
            venue="hyperliquid-simulated",
            symbol=symbol,
            side=side,
            requested_qty=qty,
            filled_qty=qty,
            avg_price=limit_price,
            order_id=f"hyper-sim-{next(self._ids)}",
            success=True,
            message=f"simulated Hyperliquid fill reduce_only={reduce_only}",
        )


class HyperliquidTradeAdapter:
    def __init__(
        self,
        *,
        private_key: str,
        wallet_address: str,
        vault_address: str | None = None,
        api_url: str = constants.MAINNET_API_URL,
        hyper_symbols: Iterable[str] = (),
        leverage: int = 1,
        is_cross: bool = True,
    ) -> None:
        self.account = Account.from_key(private_key)
        self.api_wallet_address = self.account.address.lower()
        self.master_wallet_address = wallet_address.lower()
        symbols = tuple(dict.fromkeys(hyper_symbols))
        perp_dexs = self._perp_dexs_for(symbols)
        self.margin_dex = self._margin_dex_for(symbols)
        self.info = Info(api_url, skip_ws=True, perp_dexs=perp_dexs)
        self.exchange = Exchange(
            self.account,
            api_url,
            vault_address=vault_address,
            account_address=wallet_address,
            perp_dexs=perp_dexs,
        )
        self.symbols = symbols
        self.leverage = leverage
        self.is_cross = is_cross
        self.size_decimals = self._load_size_decimals(symbols)
        self.only_isolated_symbols = self._load_only_isolated_symbols(symbols)

    async def connect(self) -> None:
        if self.leverage <= 0:
            raise ValueError("Hyperliquid leverage must be positive")
        if self.api_wallet_address != self.master_wallet_address:
            agents = await asyncio.to_thread(self.info.extra_agents, self.master_wallet_address)
            if not self._agent_authorized(self.api_wallet_address, agents):
                raise ValueError(
                    "HYPERLIQUID_PRIVATE_KEY is not the master wallet and is not an authorized "
                    "Hyperliquid API wallet for HYPERLIQUID_WALLET_ADDRESS"
                )
        for symbol in self.symbols:
            await asyncio.to_thread(
                self.exchange.update_leverage,
                self.leverage,
                symbol,
                self._use_cross_margin(symbol),
            )

    async def available_notional_usd(self) -> float | None:
        state = await asyncio.to_thread(
            self.info.user_state,
            self.master_wallet_address,
            dex=self.margin_dex,
        )
        summary = state.get("crossMarginSummary") or state.get("marginSummary") or {}
        try:
            account_value = float(summary.get("accountValue", 0) or 0)
            margin_used = float(summary.get("totalMarginUsed", 0) or 0)
        except (TypeError, ValueError):
            return None
        available_margin = max(account_value - margin_used, 0.0)
        if available_margin <= 0:
            return None
        return available_margin * self.leverage

    async def buy_hyper(
        self, hyper_symbol: str, qty: float, limit_price: float, *, reduce_only: bool
    ) -> OrderResult:
        return await self._place(hyper_symbol, True, qty, limit_price, reduce_only=reduce_only)

    async def sell_hyper(
        self, hyper_symbol: str, qty: float, limit_price: float, *, reduce_only: bool
    ) -> OrderResult:
        return await self._place(hyper_symbol, False, qty, limit_price, reduce_only=reduce_only)

    async def _place(
        self,
        symbol: str,
        is_buy: bool,
        qty: float,
        limit_price: float,
        *,
        reduce_only: bool,
    ) -> OrderResult:
        rounded_qty = self._round_size(symbol, qty)
        rounded_price = self._round_price(limit_price, is_buy=is_buy)
        response = await asyncio.to_thread(
            self.exchange.order,
            symbol,
            is_buy,
            rounded_qty,
            rounded_price,
            {"limit": {"tif": "Ioc"}},
            reduce_only,
        )
        status = response.get("status")
        data = response.get("response", {}).get("data", {})
        statuses = data.get("statuses") or []
        filled_qty = 0.0
        avg_price = 0.0
        order_id = None
        success = status == "ok"
        message = ""
        if statuses:
            first = statuses[0]
            if "filled" in first:
                filled = first["filled"]
                filled_qty = float(filled.get("totalSz", 0) or 0)
                avg_price = float(filled.get("avgPx", 0) or 0)
                order_id = str(filled.get("oid")) if filled.get("oid") is not None else None
            elif "error" in first:
                success = False
                message = str(first["error"])
        return OrderResult(
            venue="hyperliquid",
            symbol=symbol,
            side="buy" if is_buy else "sell",
            requested_qty=rounded_qty,
            filled_qty=filled_qty,
            avg_price=avg_price,
            order_id=order_id,
            success=success and filled_qty > 0,
            message=message or str(response),
        )

    @staticmethod
    def _perp_dexs_for(symbols: tuple[str, ...]) -> list[str] | None:
        dexs: list[str] = []
        for symbol in symbols:
            dex = symbol.split(":")[0] if ":" in symbol else ""
            if dex and dex not in dexs:
                dexs.append(dex)
        if not dexs:
            return None
        return ["", *dexs]

    @staticmethod
    def _margin_dex_for(symbols: tuple[str, ...]) -> str:
        dexs = {symbol.split(":")[0] for symbol in symbols if ":" in symbol}
        plain_symbols = [symbol for symbol in symbols if ":" not in symbol]
        if len(dexs) == 1 and not plain_symbols:
            return next(iter(dexs))
        return ""

    @staticmethod
    def _agent_authorized(api_wallet_address: str, agents: object) -> bool:
        if not isinstance(agents, list):
            return False
        api_wallet_address = api_wallet_address.lower()
        for agent in agents:
            if not isinstance(agent, dict):
                continue
            if str(agent.get("address", "")).lower() == api_wallet_address:
                return True
        return False

    def _load_size_decimals(self, symbols: tuple[str, ...]) -> dict[str, int]:
        if not symbols:
            meta = self.info.meta()
            return {
                item["name"]: int(item.get("szDecimals", 4))
                for item in meta.get("universe", [])
                if "name" in item
            }
        decimals: dict[str, int] = {}
        for symbol in symbols:
            try:
                asset = self.info.name_to_asset(symbol)
            except KeyError as exc:
                raise ValueError(f"unknown Hyperliquid symbol: {symbol}") from exc
            decimals[symbol] = int(self.info.asset_to_sz_decimals[asset])
        return decimals

    def _load_only_isolated_symbols(self, symbols: tuple[str, ...]) -> set[str]:
        if not symbols:
            return set()
        isolated: set[str] = set()
        for dex in sorted({symbol.split(":")[0] for symbol in symbols if ":" in symbol} or {""}):
            meta = self.info.meta(dex)
            for item in meta.get("universe", []):
                name = item.get("name")
                if name not in symbols:
                    continue
                if item.get("onlyIsolated") or item.get("marginMode") == "noCross":
                    isolated.add(str(name))
        return isolated

    def _use_cross_margin(self, symbol: str) -> bool:
        return self.is_cross and symbol not in self.only_isolated_symbols

    def _round_size(self, symbol: str, qty: float) -> float:
        decimals = self.size_decimals.get(symbol)
        if decimals is None:
            raise ValueError(f"unknown Hyperliquid symbol: {symbol}")
        quant = Decimal(1).scaleb(-decimals)
        rounded = Decimal(str(qty)).quantize(quant, rounding=ROUND_DOWN)
        if rounded <= 0:
            raise ValueError(f"rounded Hyperliquid quantity is zero for {symbol}")
        return float(rounded)

    @staticmethod
    def _round_price(price: float, *, is_buy: bool) -> float:
        if price <= 0:
            raise ValueError("price must be positive")
        value = Decimal(str(price))
        adjusted = value.adjusted()
        quant = Decimal(f"1e{adjusted - 4}")
        rounding = ROUND_CEILING if is_buy else ROUND_FLOOR
        rounded = value.quantize(quant, rounding=rounding)
        if rounded <= 0:
            raise ValueError("rounded Hyperliquid price is zero")
        return float(rounded)
