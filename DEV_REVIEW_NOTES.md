# Hyper Futu Gap Trader - Dev Review Notes

This package is a source-only review bundle. It intentionally excludes `.env`,
runtime logs, virtual environments, caches, and account secrets.

## Entry Point

- CLI entry: `python -m hyper_futu_gap_trader.cli trade-live`
- Main app: `src/hyper_futu_gap_trader/cli.py`
- Execution engine: `src/hyper_futu_gap_trader/execution.py`
- Futu trading adapter: `src/hyper_futu_gap_trader/adapters/futu_trade.py`
- Hyperliquid trading adapter: `src/hyper_futu_gap_trader/adapters/hyperliquid_trade.py`

## Timing

- `PREWARM_START`: 03:30 ET
- `SCAN_START`: 03:30 ET (aligned to prewarm; quote feeds and shortable cache warm up from 03:30 so the cache is full before entry)
- `ENTRY_START`: 04:00 ET
- `ENTRY_END`: 09:30 ET
- Entries require both Hyperliquid and stock quotes to be received at or after
  04:00 ET. Pre-open cached quotes are rejected.
- The app exits on weekends, configured US equity market holidays, or if started
  after the entry window.

## Strategy

- Tracks 20 mapped Hyperliquid synthetic equity markets versus US equities.
- Entry threshold: `MIN_ENTRY_GAP=0.012`.
- Exit threshold: `EXIT_GAP=0.003`.
- Max simultaneous pairs: `MAX_OPEN_PAIRS=3`.
- Selects top gap candidates, then sweeps each while the same-direction gap
  remains above `SWEEP_TARGET_GAP`.

## Entry Sweep Behavior

- Opening uses aggressive marketable limit prices.
- `ENTRY_TAKER_SLIPPAGE_PER_LEG` is an opening-only minimum taker depth.
- Dynamic entry limit prices also account for the gap distance above
  `SWEEP_TARGET_GAP`; the effective entry limit is the deeper of:
  - the minimum entry taker slippage, and
  - the depth implied by sweeping the gap down toward the target gap.
- If an open attempt has zero fill on both legs, the app retries a new limit
  order while the gap remains above `SWEEP_TARGET_GAP`.
- If any exposure is filled but the pair is not fully opened, the app triggers
  emergency unwind instead of continuing to add exposure.
- `SWEEP_MAX_ATTEMPTS_PER_SYMBOL` caps retry attempts.

## Futu Details

- Uses Futu OpenD `OpenSecTradeContext`.
- Futu order type is `OrderType.NORMAL` with marketable limit prices.
- Buy prices round up to the nearest cent; sell and short prices round down to
  preserve taker direction.
- Unfilled Futu orders are cancelled with `modify_order(CANCEL)` after fill
  wait timeout before a later retry can proceed.
- GUI OpenD may disable API unlock. If `FUTU_SKIP_UNLOCK=true`, the user must
  manually unlock Futu/OpenD before live trading.

## Hyperliquid Details

- Uses IOC limit orders: `{"limit": {"tif": "Ioc"}}`.
- Prices round in the safe taker direction.
- Leverage is set at startup for configured markets.
- Notional cap is aligned to available Hyperliquid margin and the configured
  leverage.

## Risk Controls

- Real trading requires `LIVE_TRADING_CONFIRM=YES_I_UNDERSTAND_REAL_ORDERS`.
- Daily loss halt: `MAX_DAILY_LOSS_USD`.
- Entries stop outside the entry window.
- Stale quotes are rejected using `MAX_QUOTE_AGE_MS`.
- Existing positions are closed when gap reaches the exit threshold, quotes
  become stale, the session ends, or daily loss halt triggers.

## Review Checklist

- Confirm the US holiday calendar is current beyond the hard-coded dates.
- Confirm Futu extended-hours permission and shorting capability are enabled.
- Confirm marketable limit depth is acceptable:
  `ENTRY_TAKER_SLIPPAGE_PER_LEG`.
- Confirm close slippage remains intentionally separate:
  `SLIPPAGE_PER_LEG_PER_FILL`.
- Confirm Hyperliquid API wallet permissions and leverage mode.
- Confirm launch/start procedure and Mac sleep settings before live use.

## Verification Already Run

- `PYTHONPATH=src .venv/bin/python -m pytest -q`
- `PYTHONPATH=src .venv/bin/python -m ruff check src tests`
