#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
export PYTHONPATH="${PWD}/src${PYTHONPATH:+:${PYTHONPATH}}"

uv run pytest
uv run ruff check .
uv run python -m hyper_futu_gap_trader.cli futu-doctor --trd-env SIMULATE --skip-unlock
uv run python - <<'PY'
from hyper_futu_gap_trader.config import ConfigError, LiveTraderConfig

try:
    config = LiveTraderConfig.from_env_file(".env")
except ConfigError as exc:
    raise SystemExit(f"config error: {exc}") from exc
print(
    "config ok: "
    f"futu={config.futu_trd_env}, "
    f"hyperliquid={config.hyperliquid_trd_env}, "
    f"hyper_notional_mode={config.hyper_notional_mode}, "
    f"hyper_leverage={config.hyper_leverage}, "
    f"max_open_pairs={config.max_open_pairs}"
)
PY
