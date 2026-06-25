from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MarketMapping:
    hyperliquid: str
    stock: str

    @property
    def eodhd_symbol(self) -> str:
        return self.stock.removesuffix(".US").removesuffix(".us")

    @property
    def futu_code(self) -> str:
        return f"US.{self.eodhd_symbol}"


DEFAULT_MAPPINGS: tuple[MarketMapping, ...] = (
    MarketMapping(hyperliquid="xyz:SPCX", stock="SPCX.US"),
    MarketMapping(hyperliquid="xyz:MU", stock="MU.US"),
    MarketMapping(hyperliquid="xyz:SNDK", stock="SNDK.US"),
    MarketMapping(hyperliquid="xyz:INTC", stock="INTC.US"),
    MarketMapping(hyperliquid="xyz:DRAM", stock="DRAM.US"),
    MarketMapping(hyperliquid="xyz:MRVL", stock="MRVL.US"),
    MarketMapping(hyperliquid="xyz:NVDA", stock="NVDA.US"),
    MarketMapping(hyperliquid="xyz:EWY", stock="EWY.US"),
    MarketMapping(hyperliquid="xyz:TSLA", stock="TSLA.US"),
    MarketMapping(hyperliquid="xyz:MSTR", stock="MSTR.US"),
    MarketMapping(hyperliquid="xyz:AMD", stock="AMD.US"),
    MarketMapping(hyperliquid="xyz:GOOGL", stock="GOOGL.US"),
    MarketMapping(hyperliquid="xyz:CRCL", stock="CRCL.US"),
    MarketMapping(hyperliquid="xyz:NBIS", stock="NBIS.US"),
    MarketMapping(hyperliquid="xyz:HOOD", stock="HOOD.US"),
    MarketMapping(hyperliquid="xyz:MSFT", stock="MSFT.US"),
    MarketMapping(hyperliquid="xyz:CRWV", stock="CRWV.US"),
    MarketMapping(hyperliquid="xyz:ORCL", stock="ORCL.US"),
    MarketMapping(hyperliquid="xyz:ARM", stock="ARM.US"),
    MarketMapping(hyperliquid="xyz:LITE", stock="LITE.US"),
    MarketMapping(hyperliquid="xyz:WDC", stock="WDC.US"),
    MarketMapping(hyperliquid="xyz:PLTR", stock="PLTR.US"),
    MarketMapping(hyperliquid="xyz:META", stock="META.US"),
    MarketMapping(hyperliquid="xyz:AAPL", stock="AAPL.US"),
    MarketMapping(hyperliquid="xyz:AMZN", stock="AMZN.US"),
    MarketMapping(hyperliquid="xyz:TSM", stock="TSM.US"),
    MarketMapping(hyperliquid="xyz:BB", stock="BB.US"),
    MarketMapping(hyperliquid="xyz:COIN", stock="COIN.US"),
    MarketMapping(hyperliquid="xyz:RKLB", stock="RKLB.US"),
    MarketMapping(hyperliquid="xyz:IBM", stock="IBM.US"),
    MarketMapping(hyperliquid="xyz:HIMS", stock="HIMS.US"),
    MarketMapping(hyperliquid="xyz:AVGO", stock="AVGO.US"),
    MarketMapping(hyperliquid="xyz:BABA", stock="BABA.US"),
    MarketMapping(hyperliquid="xyz:SMH", stock="SMH.US"),
    MarketMapping(hyperliquid="xyz:NFLX", stock="NFLX.US"),
    MarketMapping(hyperliquid="xyz:USAR", stock="USAR.US"),
    MarketMapping(hyperliquid="xyz:NOK", stock="NOK.US"),
    MarketMapping(hyperliquid="xyz:LLY", stock="LLY.US"),
    MarketMapping(hyperliquid="xyz:RIVN", stock="RIVN.US"),
    MarketMapping(hyperliquid="xyz:GME", stock="GME.US"),
    MarketMapping(hyperliquid="xyz:EWJ", stock="EWJ.US"),
    MarketMapping(hyperliquid="xyz:DELL", stock="DELL.US"),
    MarketMapping(hyperliquid="xyz:ASML", stock="ASML.US"),
    MarketMapping(hyperliquid="xyz:NOW", stock="NOW.US"),
    MarketMapping(hyperliquid="xyz:QCOM", stock="QCOM.US"),
    MarketMapping(hyperliquid="xyz:ZM", stock="ZM.US"),
    MarketMapping(hyperliquid="xyz:BE", stock="BE.US"),
    MarketMapping(hyperliquid="xyz:EWT", stock="EWT.US"),
    MarketMapping(hyperliquid="xyz:URNM", stock="URNM.US"),
    MarketMapping(hyperliquid="xyz:XLE", stock="XLE.US"),
)
