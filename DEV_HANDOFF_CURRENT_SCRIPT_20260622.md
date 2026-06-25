# Hyper/Futu Gap Trader Current Script Handoff

Date: 2026-06-22

This package contains the current local source for the Hyperliquid perpetual vs Futu US stock premarket gap trader. It intentionally excludes `.env`, `.venv`, runtime logs, and any account credentials.

## Main Entry Points

- `src/hyper_futu_gap_trader/cli.py`
  - live app orchestration
  - prewarm at 03:30 ET
  - entry gate from 04:00 ET
  - quote feed handling
  - candidate selection
  - shortable cache refresh
  - diagnostics logging
- `src/hyper_futu_gap_trader/strategy.py`
  - quote and candidate model
  - executable BBO gap calculation
  - sizing and cost model
  - top candidate selection
- `src/hyper_futu_gap_trader/execution.py`
  - concurrent stock and Hyperliquid order submission
  - taker-style crossed limit order prices
  - emergency unwind on partial open failure
  - close order handling
- `src/hyper_futu_gap_trader/adapters/`
  - Futu trade/order APIs
  - Futu market/order-book feeds
  - EODHD quote feed
  - Hyperliquid market and trade APIs

## Current Live Trading Logic

1. Start/prewarm at 03:30 ET.
2. Subscribe/poll Hyperliquid and stock quotes before the 04:00 ET entry gate.
3. Do not enter before both stock and Hyper quotes have provider and receive timestamps at or after 04:00 ET.
4. Compute executable BBO gap:
   - Long stock / short Hyper when `hyper_bid > stock_ask`.
   - Long Hyper / short stock when `stock_bid > hyper_ask`.
5. Select up to `MAX_OPEN_PAIRS` symbols by largest entry gap.
6. Use Hyper available notional as the stock-side cap so Futu stock size stays aligned with Hyperliquid capacity.
7. For stock short candidates, rely on the prewarmed Futu shortable cache instead of querying Futu on the entry hot path.
8. Open both legs concurrently with crossed limit prices.
9. Sweep/re-enter while the gap remains above `SWEEP_TARGET_GAP`.
10. Close when the executable gap shrinks to `EXIT_GAP`.

## Important Recent Fixes

- Futu US short open now uses normal Futu `SELL` order side; OpenD rejects `SELL_SHORT`.
- Shortable availability is cached and prewarmed to avoid Futu `acctradinginfo_query` rate limits.
- If shortable cache refresh starts before quotes are ready, it retries quickly until all symbols are populated.
- EODHD seconds timestamps are normalized to milliseconds.
- Futu quote polling avoids refreshing timestamps when the snapshot book is unchanged.

## Known Review Items For Dev

- Entry logs should include full trigger-time bid/ask for both venues, quote source, provider timestamp, and receive timestamp.
- Stock-side entry should probably require a Futu order-book or Futu snapshot confirmation, not only a mixed stock quote cache that may contain EODHD quotes.
- If historical replay/backtest is important, persist per-symbol BBO snapshots around 04:00 ET; 1m candle open is not enough to prove taker-fillable spread.
- Consider logging top gaps for all 20 symbols, not only top 3, during the entry window.
- Consider adding a final pre-trade quote validation immediately before order submission using Futu order book and Hyperliquid L2 snapshot.

## How To Run Tests

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q
PYTHONPATH=src .venv/bin/python -m ruff check src tests
```

## How To Start Live Trading

Use the local `.env` on the trading machine only. Do not put credentials in this package.

```bash
./scripts/start_live_launchd.sh
```

Or manually:

```bash
PYTHONPATH=src .venv/bin/python -m hyper_futu_gap_trader.cli trade-live
```
