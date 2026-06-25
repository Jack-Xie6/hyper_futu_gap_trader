#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
export PYTHONPATH="${PWD}/src${PYTHONPATH:+:${PYTHONPATH}}"

if ! grep -Eq '^FUTU_TRD_ENV=SIMULATE$' .env; then
  echo "Refusing to start: .env must contain FUTU_TRD_ENV=SIMULATE" >&2
  exit 2
fi

if ! grep -Eq '^HYPERLIQUID_TRD_ENV=SIMULATE$' .env; then
  echo "Refusing to start: .env must contain HYPERLIQUID_TRD_ENV=SIMULATE" >&2
  exit 2
fi

uv run python -m hyper_futu_gap_trader.cli trade-live
