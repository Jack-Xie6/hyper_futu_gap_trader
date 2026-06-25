#!/bin/sh
set -eu

APP_DIR="/Users/wang/Documents/codex/hyper_futu_gap_trader"
cd "$APP_DIR"

export PYTHONPATH="$APP_DIR/src"

LOG_DIR="$APP_DIR/runtime_logs/$(TZ=Asia/Hong_Kong date +%Y%m%d)"
mkdir -p "$LOG_DIR"

exec >> "$LOG_DIR/launchd.out" 2>> "$LOG_DIR/launchd.err"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] starting live trader"
exec "$APP_DIR/.venv/bin/python" -m hyper_futu_gap_trader.cli trade-live
