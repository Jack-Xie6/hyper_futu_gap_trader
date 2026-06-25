# Live Trading Runbook

Last updated: 2026-06-18 HKT.

## Verified Today

- Futu OpenD is installed and reachable at `127.0.0.1:11111`.
- Futu real US account is configured in `.env`.
- Futu extended-hours permission was confirmed through the risk disclosure page.
- Futu API real order test succeeded with `US.HOOD`:
  - Buy 1 share filled.
  - Sell 1 share filled.
  - Final `US.HOOD` quantity was 0.
- Hyperliquid API real order test succeeded with `xyz:DRAM`:
  - Buy 1.4 filled.
  - Reduce-only sell 1.4 filled.
  - Final Hyperliquid open positions and open orders were empty.
- The Futu adapter now sends `fill_outside_rth=True` for extended-hours orders.
- Hyperliquid taker order prices are rounded in the safe taker direction to satisfy exchange tick/significant-digit rules.
- Entry threshold is now 1.2% (`MIN_ENTRY_GAP=0.012`).
- Sweep target is now 1.2% (`SWEEP_TARGET_GAP=0.012`).
- Sweep max attempts per symbol is 20 (`SWEEP_MAX_ATTEMPTS_PER_SYMBOL=20`) as a safety cap; it stops earlier when the gap reaches 1.2% or the per-slot budget is exhausted.
- Sweep opens only the top three gap candidates, bounded by `MAX_OPEN_PAIRS=3`.
- Stock quotes are fed by EODHD WebSocket, local Futu OpenD order-book push, and a 1-second Futu snapshot heartbeat. The heartbeat is below Futu's `60 requests / 30 seconds` snapshot limit.
- Hyperliquid quotes are fed by both WebSocket BBO and a low-frequency REST L2 heartbeat, so quiet books do not go stale just because the WebSocket has no change event.
- Quote health is audited every 5 seconds with `quote_feed_health`.
- Entry diagnostics are audited every 1 second with `entry_diagnostics`, including best gap, stale/missing quote counts, and the current top three gaps.
- Hyperliquid leverage is configured as 10x (`HYPER_LEVERAGE=10`).
- Stock sizing is capped by the Hyperliquid notional budget, so the stock leg cannot exceed what the Hyper leg can support.
- Open-order execution now handles single-leg exceptions with emergency unwind instead of allowing a raised exception to bypass hedged cleanup.

## 2026-06-18 Incident Note

The first live scan missed the best 04:00-04:01 ET window because the initial Futu snapshot poller ran every 0.2 seconds and hit Futu OpenD's snapshot limit. Futu then returned high-frequency errors, stock quotes became stale under the old 2-second freshness threshold, and no `entry_candidates_selected` event was produced.

Fixes applied:

- Futu order-book push is now the fastest stock quote source.
- Futu snapshot polling is now a 1-second heartbeat.
- Hyperliquid has a REST L2 heartbeat in addition to WebSocket BBO.
- `MAX_QUOTE_AGE_MS` is now `10000`.
- `entry_diagnostics` makes no-trade states explainable in the audit log.

## Daily Launch

macOS LaunchAgent:

```text
/Users/wang/Library/LaunchAgents/com.wang.hyper-futu-gap-trader.plist
```

Schedule:

```text
Monday-Friday 15:30 HKT
```

This is 03:30 ET during US daylight saving time.

The LaunchAgent runs:

```text
/Users/wang/Documents/codex/hyper_futu_gap_trader/.venv/bin/python -m hyper_futu_gap_trader.cli trade-live
```

The script writes dated logs under:

```text
/Users/wang/Documents/codex/hyper_futu_gap_trader/runtime_logs/YYYYMMDD/
```

## Trading Timing

- 03:30 ET: launchd starts the process and preflights broker connections.
- 03:59 ET: the script starts Hyperliquid and stock quote streams.
- 03:59-04:00 ET: rapid scan warms up quote state, but entries are still blocked.
- 04:00-09:30 ET: entries are allowed.
- Rapid entry evaluation runs every 50 ms in addition to quote-triggered evaluation.
- When an executable gap is above 1.2%, the entry path uses taker/IOC orders.
- After each taker fill, the script checks the latest BBO again and continues only while the same-direction gap remains above 1.2% and the per-slot Hyper notional budget remains.
- Hyper budget defaults to the configured per-leg margin times leverage across three slots. Current live config is `$200 margin * 10x = $2,000 notional` per slot, three slots max. If Hyperliquid reports a positive available notional, the script uses the lower of configured budget and reported budget after `HYPER_CAP_SAFETY_FACTOR`.
- After 09:30 ET, the script closes/finishes outstanding work and exits once no positions or pending open/close operations remain.

## Useful Commands

Check launchd status:

```sh
launchctl print gui/$(id -u)/com.wang.hyper-futu-gap-trader
```

Stop the scheduled service if it is running:

```sh
launchctl kill TERM gui/$(id -u)/com.wang.hyper-futu-gap-trader
```

Unload the schedule entirely:

```sh
launchctl bootout gui/$(id -u) /Users/wang/Library/LaunchAgents/com.wang.hyper-futu-gap-trader.plist
```

Reload the scheduled service:

```sh
launchctl bootstrap gui/$(id -u) /Users/wang/Library/LaunchAgents/com.wang.hyper-futu-gap-trader.plist
```

Run checks:

```sh
PYTHONPATH=src .venv/bin/python -m pytest -q
PYTHONPATH=src .venv/bin/python -m ruff check src tests
```

## Monday Preflight

Use this before the next live session:

```sh
PYTHONPATH=src .venv/bin/python -m pytest -q
PYTHONPATH=src .venv/bin/python -m ruff check src tests
PYTHONPATH=src .venv/bin/python -m hyper_futu_gap_trader.cli futu-doctor --trd-env REAL --skip-unlock --json
launchctl print gui/$(id -u)/com.wang.hyper-futu-gap-trader
```

At 03:59-04:00 ET, confirm the audit log shows:

- `live_trader_started`
- `quote_feed_health` with `stock_fresh` close to 20 and `hyper_fresh` close to 20
- `entry_diagnostics` every second, especially `best_gap`, `above_entry_gap`, `stale_hyper`, and `stale_stock`
