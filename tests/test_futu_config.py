from __future__ import annotations

from pathlib import Path

from hyper_futu_gap_trader.config import LiveTraderConfig


def write_env(path: Path, *, trd_env: str = "SIMULATE", acc_id: str = "17418436") -> None:
    path.write_text(
        "\n".join(
            [
                "EODHD_API_TOKEN=eod",
                "FUTU_OPEND_HOST=127.0.0.1",
                "FUTU_OPEND_PORT=11111",
                f"FUTU_ACC_ID={acc_id}",
                "FUTU_UNLOCK_PASSWORD=secret",
                f"FUTU_TRD_ENV={trd_env}",
                "HYPERLIQUID_TRD_ENV=SIMULATE",
                "HYPERLIQUID_PRIVATE_KEY=0x0000000000000000000000000000000000000000000000000000000000000001",
                "HYPERLIQUID_WALLET_ADDRESS=0x0000000000000000000000000000000000000000",
                "HYPERLIQUID_VAULT_ADDRESS=",
                "HYPER_NOTIONAL_MODE=MATCH_STOCK",
                "HYPER_MARGIN_PER_LEG_USD=",
                "HYPER_LEVERAGE=1",
                "HYPER_IS_CROSS=true",
                "MAX_OPEN_PAIRS=3",
                "NOTIONAL_PER_LEG_USD=1000",
                "MAX_DYNAMIC_NOTIONAL_PER_LEG_USD=2200",
                "MAX_QUOTE_AGE_MS=2000",
                "MIN_ENTRY_GAP=0.01",
                "MIN_EXPECTED_NET_EDGE=0",
                "EXIT_GAP=0.003",
                "SLIPPAGE_PER_LEG_PER_FILL=0.005",
                "ENTRY_TAKER_SLIPPAGE_PER_LEG=0.01",
                "HYPER_FEE_PER_FILL=0.0005",
                "MAX_DAILY_LOSS_USD=150",
                "COOLDOWN_AFTER_CLOSE_SECONDS=300",
                "MIN_ENTRY_PERSIST_MS=0",
                "SWEEP_TARGET_GAP=0.012",
                "SWEEP_MAX_ATTEMPTS_PER_SYMBOL=3",
                "HYPER_CAP_SAFETY_FACTOR=0.95",
            ]
        )
    )


def test_config_accepts_simulate_futu_environment(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_env(env, trd_env="SIMULATE")

    config = LiveTraderConfig.from_env_file(env)

    assert config.futu_trd_env == "SIMULATE"
    assert config.futu_acc_id == 17418436
    assert config.min_entry_gap == 0.01
    assert config.min_expected_net_edge == 0
    assert config.max_dynamic_notional_per_leg_usd == 2200
    assert config.min_entry_persist_ms == 0
    assert config.hyper_notional_mode == "MATCH_STOCK"
    assert config.hyper_margin_per_leg_usd is None
    assert config.hyper_leverage == 1
    assert config.hyper_is_cross is True
    assert config.entry_taker_slippage_per_leg == 0.01
    assert config.sweep_target_gap == 0.012
    assert config.sweep_max_attempts_per_symbol == 3
    assert config.hyper_cap_safety_factor == 0.95
    assert config.max_open_notional_imbalance_ratio == 0.20


def test_config_accepts_real_futu_environment(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_env(env, trd_env="REAL", acc_id="281756481168730525")
    content = env.read_text()
    content += "\nLIVE_TRADING_CONFIRM=YES_I_UNDERSTAND_REAL_ORDERS\n"
    env.write_text(content)

    config = LiveTraderConfig.from_env_file(env)

    assert config.futu_trd_env == "REAL"
    assert config.futu_acc_id == 281756481168730525


def test_config_allows_simulate_futu_without_unlock_password(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_env(env, trd_env="SIMULATE")
    env.write_text(env.read_text().replace("FUTU_UNLOCK_PASSWORD=secret", "FUTU_UNLOCK_PASSWORD="))

    config = LiveTraderConfig.from_env_file(env)

    assert config.futu_trd_env == "SIMULATE"
    assert config.futu_unlock_password == ""


def test_config_requires_confirm_for_real_futu_environment(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_env(env, trd_env="REAL", acc_id="281756481168730525")

    try:
        LiveTraderConfig.from_env_file(env)
    except ValueError as exc:
        assert "LIVE_TRADING_CONFIRM" in str(exc)
    else:
        raise AssertionError("REAL Futu mode should require explicit live-trading confirmation")


def test_config_accepts_hyperliquid_simulate_without_wallet_secrets(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_env(env)
    content = env.read_text()
    content = content.replace("HYPERLIQUID_PRIVATE_KEY=0x0000000000000000000000000000000000000000000000000000000000000001", "HYPERLIQUID_PRIVATE_KEY=")
    content = content.replace("HYPERLIQUID_WALLET_ADDRESS=0x0000000000000000000000000000000000000000", "HYPERLIQUID_WALLET_ADDRESS=")
    env.write_text(content)

    config = LiveTraderConfig.from_env_file(env)

    assert config.hyperliquid_trd_env == "SIMULATE"
    assert config.hyperliquid_private_key == ""
    assert config.hyperliquid_wallet_address == ""


def test_config_requires_hyperliquid_wallet_secrets_for_real(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_env(env)
    content = env.read_text()
    content = content.replace("HYPERLIQUID_TRD_ENV=SIMULATE", "HYPERLIQUID_TRD_ENV=REAL")
    content = content.replace("HYPERLIQUID_PRIVATE_KEY=0x0000000000000000000000000000000000000000000000000000000000000001", "HYPERLIQUID_PRIVATE_KEY=")
    content += "\nLIVE_TRADING_CONFIRM=YES_I_UNDERSTAND_REAL_ORDERS\n"
    env.write_text(content)

    try:
        LiveTraderConfig.from_env_file(env)
    except ValueError as exc:
        assert "HYPERLIQUID_PRIVATE_KEY" in str(exc)
    else:
        raise AssertionError("REAL Hyperliquid mode should require wallet secrets")


def test_config_accepts_margin_leverage_hyper_notional_mode(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_env(env)
    content = env.read_text()
    content = content.replace("HYPER_NOTIONAL_MODE=MATCH_STOCK", "HYPER_NOTIONAL_MODE=MARGIN_LEVERAGE")
    content = content.replace("HYPER_MARGIN_PER_LEG_USD=", "HYPER_MARGIN_PER_LEG_USD=200")
    content = content.replace("HYPER_LEVERAGE=1", "HYPER_LEVERAGE=5")
    content = content.replace("HYPER_IS_CROSS=true", "HYPER_IS_CROSS=false")
    env.write_text(content)

    config = LiveTraderConfig.from_env_file(env)

    assert config.hyper_notional_mode == "MARGIN_LEVERAGE"
    assert config.hyper_margin_per_leg_usd == 200
    assert config.hyper_leverage == 5
    assert config.hyper_is_cross is False


def test_config_requires_margin_when_using_margin_leverage_mode(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_env(env)
    env.write_text(
        env.read_text().replace("HYPER_NOTIONAL_MODE=MATCH_STOCK", "HYPER_NOTIONAL_MODE=MARGIN_LEVERAGE")
    )

    try:
        LiveTraderConfig.from_env_file(env)
    except ValueError as exc:
        assert "HYPER_MARGIN_PER_LEG_USD" in str(exc)
    else:
        raise AssertionError("MARGIN_LEVERAGE mode should require margin amount")


def test_config_accepts_hyperliquid_testnet_with_wallet_secrets(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_env(env)
    content = env.read_text()
    content = content.replace("HYPERLIQUID_TRD_ENV=SIMULATE", "HYPERLIQUID_TRD_ENV=TESTNET")
    env.write_text(content)

    config = LiveTraderConfig.from_env_file(env)

    assert config.hyperliquid_trd_env == "TESTNET"


def test_config_requires_hyperliquid_wallet_secrets_for_testnet(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    write_env(env)
    content = env.read_text()
    content = content.replace("HYPERLIQUID_TRD_ENV=SIMULATE", "HYPERLIQUID_TRD_ENV=TESTNET")
    content = content.replace("HYPERLIQUID_WALLET_ADDRESS=0x0000000000000000000000000000000000000000", "HYPERLIQUID_WALLET_ADDRESS=")
    env.write_text(content)

    try:
        LiveTraderConfig.from_env_file(env)
    except ValueError as exc:
        assert "HYPERLIQUID_WALLET_ADDRESS" in str(exc)
    else:
        raise AssertionError("TESTNET Hyperliquid mode should require wallet secrets")
