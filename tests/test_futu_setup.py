from __future__ import annotations

from hyper_futu_gap_trader.futu_setup import (
    FutuDoctorCheck,
    FutuDoctorConfig,
    FutuDoctorResult,
    load_futu_doctor_config,
    normalize_trd_env,
)


def test_normalize_trd_env_accepts_real_and_simulate_aliases() -> None:
    assert normalize_trd_env("REAL") == "REAL"
    assert normalize_trd_env("real") == "REAL"
    assert normalize_trd_env("SIMULATE") == "SIMULATE"
    assert normalize_trd_env("paper") == "SIMULATE"
    assert normalize_trd_env("virtual") == "SIMULATE"


def test_normalize_trd_env_rejects_unknown_values() -> None:
    try:
        normalize_trd_env("demo")
    except ValueError as exc:
        assert "FUTU_TRD_ENV" in str(exc)
    else:
        raise AssertionError("unknown trade env should fail fast")


def test_doctor_result_ok_requires_all_required_checks() -> None:
    result = FutuDoctorResult(
        checks=[
            FutuDoctorCheck("sdk", True, "futu-api installed"),
            FutuDoctorCheck("opend_tcp", True, "OpenD reachable"),
            FutuDoctorCheck("trade_env", True, "REAL selected"),
            FutuDoctorCheck("unlock", False, "unlock failed"),
        ],
        details={"host": "127.0.0.1", "port": 11111, "trd_env": "REAL"},
    )

    assert not result.ok
    payload = result.to_dict()
    assert payload["ok"] is False
    assert payload["checks"][3]["name"] == "unlock"
    assert payload["details"]["trd_env"] == "REAL"


def test_doctor_result_text_does_not_include_password() -> None:
    result = FutuDoctorResult(
        checks=[FutuDoctorCheck("sdk", True, "futu-api installed")],
        details={"unlock_password": "secret", "host": "127.0.0.1"},
    )

    text = result.to_text()

    assert "secret" not in text
    assert "unlock_password" not in text
    assert "sdk" in text


def test_doctor_config_defaults_to_us_trade_market() -> None:
    config = FutuDoctorConfig(host="127.0.0.1", port=11111, trd_env="SIMULATE")

    assert config.trd_market == "US"


def test_load_doctor_config_keeps_us_trade_market(tmp_path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "\n".join(
            [
                "FUTU_OPEND_HOST=127.0.0.1",
                "FUTU_OPEND_PORT=11111",
                "FUTU_ACC_ID=17418436",
                "FUTU_TRD_ENV=SIMULATE",
            ]
        )
    )

    config = load_futu_doctor_config(env)

    assert config.acc_id == 17418436
    assert config.trd_env == "SIMULATE"
    assert config.trd_market == "US"
