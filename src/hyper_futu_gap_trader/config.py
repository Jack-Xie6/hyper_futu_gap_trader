from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class LiveTraderConfig:
    eodhd_api_token: str
    futu_opend_host: str
    futu_opend_port: int
    futu_acc_id: int
    futu_unlock_password: str
    futu_skip_unlock: bool
    futu_trd_env: str
    hyperliquid_trd_env: str
    hyperliquid_private_key: str
    hyperliquid_wallet_address: str
    hyperliquid_vault_address: str | None
    hyper_notional_mode: str
    hyper_margin_per_leg_usd: float | None
    hyper_leverage: int
    hyper_is_cross: bool
    max_open_pairs: int
    notional_per_leg_usd: float
    max_dynamic_notional_per_leg_usd: float
    max_quote_age_ms: int
    min_entry_gap: float
    min_expected_net_edge: float
    exit_gap: float
    slippage_per_leg_per_fill: float
    entry_taker_slippage_per_leg: float
    hyper_fee_per_fill: float
    futu_commission_per_share: float
    futu_commission_min: float
    futu_platform_per_share: float
    futu_platform_min: float
    futu_sec_fee_rate: float
    futu_taf_per_share: float
    futu_taf_max: float
    stock_short_roundtrip_cost: float
    max_daily_loss_usd: float
    cooldown_after_close_seconds: int
    min_entry_persist_ms: int
    sweep_target_gap: float
    sweep_max_attempts_per_symbol: int
    hyper_cap_safety_factor: float
    max_open_notional_imbalance_ratio: float
    live_trading_confirm: str

    @classmethod
    def from_env_file(cls, path: str | Path = ".env") -> LiveTraderConfig:
        env_path = Path(path)
        if not env_path.exists():
            raise ConfigError(f"missing env file: {env_path}")
        values = {key: (value or "").strip() for key, value in dotenv_values(env_path).items()}
        required = [
            "EODHD_API_TOKEN",
            "FUTU_OPEND_HOST",
            "FUTU_OPEND_PORT",
            "FUTU_ACC_ID",
            "FUTU_TRD_ENV",
            "HYPERLIQUID_TRD_ENV",
            "MAX_OPEN_PAIRS",
            "NOTIONAL_PER_LEG_USD",
            "MAX_DYNAMIC_NOTIONAL_PER_LEG_USD",
            "MAX_QUOTE_AGE_MS",
            "MIN_ENTRY_GAP",
            "EXIT_GAP",
            "SLIPPAGE_PER_LEG_PER_FILL",
            "HYPER_FEE_PER_FILL",
            "MAX_DAILY_LOSS_USD",
            "COOLDOWN_AFTER_CLOSE_SECONDS",
            "MIN_ENTRY_PERSIST_MS",
        ]
        missing = [key for key in required if not values.get(key)]
        if missing:
            raise ConfigError(f"missing required env values: {', '.join(missing)}")
        futu_env = values["FUTU_TRD_ENV"].upper()
        if futu_env not in {"REAL", "SIMULATE"}:
            raise ConfigError("FUTU_TRD_ENV must be REAL or SIMULATE")
        hyper_env = values["HYPERLIQUID_TRD_ENV"].upper()
        if hyper_env not in {"REAL", "SIMULATE", "TESTNET"}:
            raise ConfigError("HYPERLIQUID_TRD_ENV must be REAL, SIMULATE, or TESTNET")
        hyper_notional_mode = (values.get("HYPER_NOTIONAL_MODE") or "MATCH_STOCK").upper()
        if hyper_notional_mode not in {"MATCH_STOCK", "MARGIN_LEVERAGE"}:
            raise ConfigError("HYPER_NOTIONAL_MODE must be MATCH_STOCK or MARGIN_LEVERAGE")
        hyper_leverage = _positive_int(values, "HYPER_LEVERAGE", default=1)
        hyper_margin_per_leg_usd = _optional_positive_float(values, "HYPER_MARGIN_PER_LEG_USD")
        if hyper_notional_mode == "MARGIN_LEVERAGE" and hyper_margin_per_leg_usd is None:
            raise ConfigError(
                "HYPER_MARGIN_PER_LEG_USD is required when HYPER_NOTIONAL_MODE=MARGIN_LEVERAGE"
            )
        hyper_is_cross = _to_bool(values.get("HYPER_IS_CROSS"), default=True)
        futu_skip_unlock = _to_bool(values.get("FUTU_SKIP_UNLOCK"), default=False)
        if futu_env == "REAL" and not values.get("FUTU_UNLOCK_PASSWORD"):
            raise ConfigError("FUTU_UNLOCK_PASSWORD is required when FUTU_TRD_ENV=REAL")
        if hyper_env in {"REAL", "TESTNET"}:
            missing_hyper = [
                key
                for key in ("HYPERLIQUID_PRIVATE_KEY", "HYPERLIQUID_WALLET_ADDRESS")
                if not values.get(key)
            ]
            if missing_hyper:
                raise ConfigError(f"missing required env values: {', '.join(missing_hyper)}")
        live_trading_confirm = values.get("LIVE_TRADING_CONFIRM", "")
        if (
            "REAL" in {futu_env, hyper_env}
            and live_trading_confirm != "YES_I_UNDERSTAND_REAL_ORDERS"
        ):
            raise ConfigError(
                "LIVE_TRADING_CONFIRM=YES_I_UNDERSTAND_REAL_ORDERS is required for REAL trading"
            )
        return cls(
            eodhd_api_token=values["EODHD_API_TOKEN"],
            futu_opend_host=values["FUTU_OPEND_HOST"],
            futu_opend_port=_to_int(values, "FUTU_OPEND_PORT"),
            futu_acc_id=_to_int(values, "FUTU_ACC_ID"),
            futu_unlock_password=values["FUTU_UNLOCK_PASSWORD"],
            futu_skip_unlock=futu_skip_unlock,
            futu_trd_env=futu_env,
            hyperliquid_trd_env=hyper_env,
            hyperliquid_private_key=values.get("HYPERLIQUID_PRIVATE_KEY", ""),
            hyperliquid_wallet_address=values.get("HYPERLIQUID_WALLET_ADDRESS", ""),
            hyperliquid_vault_address=values.get("HYPERLIQUID_VAULT_ADDRESS") or None,
            hyper_notional_mode=hyper_notional_mode,
            hyper_margin_per_leg_usd=hyper_margin_per_leg_usd,
            hyper_leverage=hyper_leverage,
            hyper_is_cross=hyper_is_cross,
            max_open_pairs=_positive_int(values, "MAX_OPEN_PAIRS"),
            notional_per_leg_usd=_positive_float(values, "NOTIONAL_PER_LEG_USD"),
            max_dynamic_notional_per_leg_usd=_positive_float(
                values, "MAX_DYNAMIC_NOTIONAL_PER_LEG_USD"
            ),
            max_quote_age_ms=_positive_int(values, "MAX_QUOTE_AGE_MS"),
            min_entry_gap=_positive_float(values, "MIN_ENTRY_GAP"),
            min_expected_net_edge=_to_float(values, "MIN_EXPECTED_NET_EDGE", default=0.0),
            exit_gap=_non_negative_float(values, "EXIT_GAP"),
            slippage_per_leg_per_fill=_non_negative_float(values, "SLIPPAGE_PER_LEG_PER_FILL"),
            entry_taker_slippage_per_leg=_non_negative_float(
                values, "ENTRY_TAKER_SLIPPAGE_PER_LEG", default=0.01
            ),
            hyper_fee_per_fill=_non_negative_float(values, "HYPER_FEE_PER_FILL"),
            futu_commission_per_share=_non_negative_float(
                values, "FUTU_COMMISSION_PER_SHARE", default=0.0049
            ),
            futu_commission_min=_non_negative_float(values, "FUTU_COMMISSION_MIN", default=0.99),
            futu_platform_per_share=_non_negative_float(
                values, "FUTU_PLATFORM_PER_SHARE", default=0.005
            ),
            futu_platform_min=_non_negative_float(values, "FUTU_PLATFORM_MIN", default=1.0),
            futu_sec_fee_rate=_non_negative_float(values, "FUTU_SEC_FEE_RATE", default=0.0000278),
            futu_taf_per_share=_non_negative_float(
                values, "FUTU_TAF_PER_SHARE", default=0.000166
            ),
            futu_taf_max=_non_negative_float(values, "FUTU_TAF_MAX", default=8.30),
            stock_short_roundtrip_cost=_non_negative_float(
                values, "STOCK_SHORT_ROUNDTRIP_COST", default=0.0
            ),
            max_daily_loss_usd=_positive_float(values, "MAX_DAILY_LOSS_USD"),
            cooldown_after_close_seconds=_positive_int(values, "COOLDOWN_AFTER_CLOSE_SECONDS"),
            min_entry_persist_ms=_non_negative_int(values, "MIN_ENTRY_PERSIST_MS"),
            sweep_target_gap=_non_negative_float(values, "SWEEP_TARGET_GAP", default=0.012),
            sweep_max_attempts_per_symbol=_positive_int(
                values, "SWEEP_MAX_ATTEMPTS_PER_SYMBOL", default=3
            ),
            hyper_cap_safety_factor=_fraction_float(
                values, "HYPER_CAP_SAFETY_FACTOR", default=0.95
            ),
            max_open_notional_imbalance_ratio=_fraction_float(
                values, "MAX_OPEN_NOTIONAL_IMBALANCE_RATIO", default=0.20
            ),
            live_trading_confirm=live_trading_confirm,
        )


def _to_int(values: dict[str, str], key: str) -> int:
    try:
        return int(values[key])
    except (KeyError, ValueError) as exc:
        raise ConfigError(f"{key} must be an integer") from exc


def _to_float(values: dict[str, str], key: str, default: float | None = None) -> float:
    raw = values.get(key)
    if not raw and default is not None:
        return default
    try:
        return float(raw or "")
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number") from exc


def _positive_int(values: dict[str, str], key: str, *, default: int | None = None) -> int:
    if default is not None and not values.get(key):
        value = default
    else:
        value = _to_int(values, key)
    if value <= 0:
        raise ConfigError(f"{key} must be positive")
    return value


def _non_negative_int(values: dict[str, str], key: str) -> int:
    value = _to_int(values, key)
    if value < 0:
        raise ConfigError(f"{key} must be non-negative")
    return value


def _positive_float(values: dict[str, str], key: str) -> float:
    value = _to_float(values, key)
    if value <= 0:
        raise ConfigError(f"{key} must be positive")
    return value


def _optional_positive_float(values: dict[str, str], key: str) -> float | None:
    if not values.get(key):
        return None
    value = _to_float(values, key)
    if value <= 0:
        raise ConfigError(f"{key} must be positive")
    return value


def _non_negative_float(
    values: dict[str, str],
    key: str,
    *,
    default: float | None = None,
) -> float:
    value = _to_float(values, key, default)
    if value < 0:
        raise ConfigError(f"{key} must be non-negative")
    return value


def _fraction_float(values: dict[str, str], key: str, *, default: float) -> float:
    value = _to_float(values, key, default)
    if value <= 0 or value > 1:
        raise ConfigError(f"{key} must be > 0 and <= 1")
    return value


def _to_bool(value: str | None, *, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    raise ConfigError("HYPER_IS_CROSS must be true or false")
