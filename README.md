# Hyper Futu Gap Trader

Premarket executable-gap trader for Hyperliquid TradeXYZ markets vs Futu US stock execution.

This project is intentionally isolated from `financial-agent`. It does not read `financial-agent\.env`.
The Futu side can run against either `REAL` or `SIMULATE` through `FUTU_TRD_ENV`.
The Hyperliquid execution side can run against `REAL`, `SIMULATE`, or `TESTNET` through `HYPERLIQUID_TRD_ENV`.

## Setup

```powershell
cd /Users/wang/Documents/codex/hyper_futu_gap_trader
uv sync
cp .env.example .env
```

Fill `.env` with real credentials. `.env` is ignored by git.

## Futu OpenD Setup

Official references:

- Futu API overview: https://openapi.futunn.com/futu-api-doc/en/intro/intro.html
- OpenD setup/download: https://openapi.futunn.com/futu-api-doc/en/quick/opend-base.html
- Python SDK environment: https://openapi.futunn.com/futu-api-doc/en/quick/env.html

Futu API requires both pieces:

1. Install and start Futu OpenD. OpenD is the local TCP gateway between this Python process and Futu servers.
2. Install the Python SDK. This project installs `futu-api` through `uv sync`.
3. Log in to OpenD with the Futu/Futubull account.
4. Confirm the OpenD API listener is reachable, usually `127.0.0.1:11111`.
5. Set `FUTU_TRD_ENV`:
   - `REAL` for live trading.
   - `SIMULATE` for virtual/paper validation through Futu.

Use `futu-doctor` to validate either environment before starting the trader. It never places orders.

```powershell
PYTHONPATH=src uv run python -m hyper_futu_gap_trader.cli futu-doctor --trd-env SIMULATE
PYTHONPATH=src uv run python -m hyper_futu_gap_trader.cli futu-doctor --trd-env REAL
PYTHONPATH=src uv run python -m hyper_futu_gap_trader.cli futu-doctor --trd-env REAL --json
```

If OpenD is logged in but the trade unlock password is not ready, run:

```powershell
PYTHONPATH=src uv run python -m hyper_futu_gap_trader.cli futu-doctor --trd-env REAL --skip-unlock
```

That only validates SDK, TCP connectivity, account list, and selected trade environment. Full acceptance should run without `--skip-unlock`.

## Run

```powershell
PYTHONPATH=src uv run python -m hyper_futu_gap_trader.cli trade-live
```

The Futu broker environment is selected by `.env`:

- `FUTU_TRD_ENV=SIMULATE` sends Futu orders to a US simulated account.
- `FUTU_TRD_ENV=REAL` sends Futu orders to a real US account.

The Hyperliquid execution environment is selected by `.env`:

- `HYPERLIQUID_TRD_ENV=SIMULATE` returns simulated Hyperliquid fills and does not send Hyperliquid orders.
- `HYPERLIQUID_TRD_ENV=TESTNET` sends Hyperliquid orders to the official testnet API.
- `HYPERLIQUID_TRD_ENV=REAL` sends real Hyperliquid orders through the configured wallet.

For Hyperliquid, `HYPERLIQUID_WALLET_ADDRESS` should be the main account shown in the app. `HYPERLIQUID_PRIVATE_KEY` can be either that same wallet's private key or an approved API wallet private key from the Hyperliquid API page. If an API wallet is used, the trader verifies that it is listed under the main account before setting leverage or trading.

For end-to-end virtual testing, use:

```env
FUTU_TRD_ENV=SIMULATE
HYPERLIQUID_TRD_ENV=SIMULATE
```

Hyperliquid leverage is controlled separately:

```env
HYPER_LEVERAGE=5
HYPER_IS_CROSS=true
```

By default, `HYPER_NOTIONAL_MODE=MATCH_STOCK`. In that mode, the Hyperliquid order notional matches the planned Futu stock notional, and the configured leverage only changes the Hyperliquid margin requirement. For example, a $1,000 stock leg with `HYPER_LEVERAGE=5` targets a $1,000 Hyperliquid exposure with roughly $200 margin.

If you want to size Hyperliquid from an explicit margin amount, use:

```env
HYPER_NOTIONAL_MODE=MARGIN_LEVERAGE
HYPER_MARGIN_PER_LEG_USD=200
HYPER_LEVERAGE=5
```

That produces a $1,000 Hyperliquid order notional (`200 * 5`). Set `HYPER_MARGIN_PER_LEG_USD * HYPER_LEVERAGE` to the stock amount you want to match.

For Hyperliquid API testnet validation, use:

```env
HYPERLIQUID_TRD_ENV=TESTNET
```

The testnet currently supports crypto testnet symbols such as `BTC` and `ETH`; it does not expose the TradeXYZ `xyz:*` US stock contracts used by the production gap strategy.

For live trading, both sides must be intentionally set:

```env
FUTU_TRD_ENV=REAL
HYPERLIQUID_TRD_ENV=REAL
LIVE_TRADING_CONFIRM=YES_I_UNDERSTAND_REAL_ORDERS
```

If credentials, Futu OpenD, Hyperliquid wallet, or EODHD token are missing, the CLI exits before trading.

## Behavior

- Monitors the configured 20 mappings during US premarket.
- Uses EODHD L1 bid/ask for the stock side.
- Uses Hyperliquid BBO for the Hyperliquid side.
- Trades both directions:
  - Hyperliquid high: long Futu stock, short Hyperliquid.
  - Stock high: long Hyperliquid, short Futu stock.
- Opens at most 3 pairs at a time.
- Uses $1,000 notional per leg by default.
- Hyperliquid defaults to matching the planned stock notional; optional margin-times-leverage sizing is available through `HYPER_NOTIONAL_MODE=MARGIN_LEVERAGE`.
- If $1,000 cannot buy or short 1 whole stock share, sizes that pair up to 1 share when the required stock notional is at or below `MAX_DYNAMIC_NOTIONAL_PER_LEG_USD`.
- Skips the pair when 1 whole stock share would exceed `MAX_DYNAMIC_NOTIONAL_PER_LEG_USD`.
- Enters the top raw executable gaps during premarket, with `MIN_ENTRY_GAP=0.01` by default.
- `MIN_ENTRY_PERSIST_MS=0` means a gap does not need to persist before entry.
- Estimated net edge still includes exit gap, slippage, Hyperliquid fees, Futu per-order stock fees, sell-side regulatory fees, and configured stock short cost, but it is logged for review rather than used as the entry gate.
- Closes when the directional gap converges to 0.3% or below.

## Cost Model

Futu stock fees are modeled per order rather than as one fixed percentage:

```text
stock_order_fee =
  max(qty * FUTU_COMMISSION_PER_SHARE, FUTU_COMMISSION_MIN)
+ max(qty * FUTU_PLATFORM_PER_SHARE, FUTU_PLATFORM_MIN)
+ sell_side_regulatory_fees
```

Sell-side regulatory fees are:

```text
SEC fee = notional * FUTU_SEC_FEE_RATE
TAF fee = min(qty * FUTU_TAF_PER_SHARE, FUTU_TAF_MAX)
```

The strategy converts the stock round-trip dollar fee back into an edge ratio by dividing by `NOTIONAL_PER_LEG_USD`.
For dynamic 1-share sizing, it divides by the actual planned stock notional instead.

## Audit Logs

Runtime audit events are written to:

```text
runtime_logs/YYYYMMDD/live_gap_trader.jsonl
```

Do not place secrets in audit log fields.
