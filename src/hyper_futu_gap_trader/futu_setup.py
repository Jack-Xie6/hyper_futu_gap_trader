from __future__ import annotations

import socket
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

SENSITIVE_DETAIL_KEYS = ("password", "private", "secret", "token", "key")


@dataclass(frozen=True)
class FutuDoctorCheck:
    name: str
    ok: bool
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "message": self.message}


@dataclass(frozen=True)
class FutuDoctorResult:
    checks: list[FutuDoctorCheck]
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "checks": [check.to_dict() for check in self.checks],
            "details": _safe_details(self.details),
        }

    def to_text(self) -> str:
        lines = [f"Futu doctor: {'OK' if self.ok else 'FAILED'}"]
        details = _safe_details(self.details)
        if details:
            lines.append("Details:")
            for key in sorted(details):
                lines.append(f"  {key}: {details[key]}")
        lines.append("Checks:")
        for check in self.checks:
            marker = "OK" if check.ok else "FAIL"
            lines.append(f"  [{marker}] {check.name}: {check.message}")
        return "\n".join(lines)


@dataclass(frozen=True)
class FutuDoctorConfig:
    host: str
    port: int
    trd_env: str
    trd_market: str = "US"
    acc_id: int | None = None
    unlock_password: str | None = None
    unlock: bool = True
    tcp_timeout_seconds: float = 2.0


def normalize_trd_env(value: str) -> str:
    normalized = value.strip().upper()
    aliases = {
        "REAL": "REAL",
        "LIVE": "REAL",
        "SIM": "SIMULATE",
        "SIMULATE": "SIMULATE",
        "SIMULATED": "SIMULATE",
        "PAPER": "SIMULATE",
        "VIRTUAL": "SIMULATE",
    }
    try:
        return aliases[normalized]
    except KeyError as exc:
        raise ValueError("FUTU_TRD_ENV must be REAL or SIMULATE") from exc


def load_futu_doctor_config(
    env_path: str | Path,
    *,
    trd_env_override: str | None = None,
    unlock: bool = True,
) -> FutuDoctorConfig:
    values = {key: (value or "").strip() for key, value in dotenv_values(env_path).items()}
    host = values.get("FUTU_OPEND_HOST") or "127.0.0.1"
    port = _to_int(values.get("FUTU_OPEND_PORT") or "11111", "FUTU_OPEND_PORT")
    raw_env = trd_env_override or values.get("FUTU_TRD_ENV") or "REAL"
    acc_id = values.get("FUTU_ACC_ID")
    return FutuDoctorConfig(
        host=host,
        port=port,
        trd_env=normalize_trd_env(raw_env),
        trd_market="US",
        acc_id=_to_int(acc_id, "FUTU_ACC_ID") if acc_id else None,
        unlock_password=values.get("FUTU_UNLOCK_PASSWORD") or None,
        unlock=unlock,
    )


def run_futu_doctor(config: FutuDoctorConfig) -> FutuDoctorResult:
    checks: list[FutuDoctorCheck] = []
    details: dict[str, Any] = {
        "host": config.host,
        "port": config.port,
        "trd_env": config.trd_env,
        "trd_market": config.trd_market,
        "acc_id": config.acc_id or "",
    }

    sdk_ok, sdk_message, futu_module = _check_sdk()
    checks.append(FutuDoctorCheck("sdk", sdk_ok, sdk_message))

    env_ok, env_message, sdk_trd_env = _resolve_sdk_trd_env(futu_module, config.trd_env)
    checks.append(FutuDoctorCheck("trade_env", env_ok, env_message))
    market_ok, market_message, sdk_trd_market = _resolve_sdk_trd_market(
        futu_module, config.trd_market
    )
    checks.append(FutuDoctorCheck("trade_market", market_ok, market_message))

    tcp_ok, tcp_message = _check_tcp(config.host, config.port, config.tcp_timeout_seconds)
    checks.append(FutuDoctorCheck("opend_tcp", tcp_ok, tcp_message))

    if not sdk_ok or not env_ok or not market_ok or not tcp_ok:
        return FutuDoctorResult(checks=checks, details=details)

    ctx = None
    try:
        ctx = futu_module.OpenSecTradeContext(
            filter_trdmarket=sdk_trd_market,
            host=config.host,
            port=config.port,
        )
        account_ok, account_message = _check_account_list(ctx, config.acc_id, sdk_trd_env)
        checks.append(FutuDoctorCheck("account", account_ok, account_message))
        if config.unlock:
            unlock_ok, unlock_message = _check_unlock(ctx, config.unlock_password)
            checks.append(FutuDoctorCheck("unlock", unlock_ok, unlock_message))
        else:
            checks.append(FutuDoctorCheck("unlock", True, "skipped by --skip-unlock"))
    except Exception as exc:
        checks.append(FutuDoctorCheck("opend_session", False, str(exc)))
    finally:
        if ctx is not None and hasattr(ctx, "close"):
            ctx.close()

    return FutuDoctorResult(checks=checks, details=details)


def _check_sdk() -> tuple[bool, str, Any | None]:
    try:
        import futu
    except Exception as exc:
        return False, f"futu-api import failed: {exc}", None
    try:
        version = metadata.version("futu-api")
    except metadata.PackageNotFoundError:
        version = "installed"
    return True, f"futu-api {version} import ok", futu


def _resolve_sdk_trd_env(futu_module: Any | None, trd_env: str) -> tuple[bool, str, Any | None]:
    if futu_module is None:
        return False, "futu-api unavailable", None
    try:
        sdk_value = getattr(futu_module.TrdEnv, trd_env)
    except AttributeError:
        return False, f"futu-api TrdEnv.{trd_env} unavailable", None
    return True, f"{trd_env} selected", sdk_value


def _resolve_sdk_trd_market(
    futu_module: Any | None, trd_market: str
) -> tuple[bool, str, Any | None]:
    if futu_module is None:
        return False, "futu-api unavailable", None
    try:
        sdk_value = getattr(futu_module.TrdMarket, trd_market)
    except AttributeError:
        return False, f"futu-api TrdMarket.{trd_market} unavailable", None
    return True, f"{trd_market} selected", sdk_value


def _check_tcp(host: str, port: int, timeout_seconds: float) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout_seconds):
            return True, f"{host}:{port} reachable"
    except OSError as exc:
        return False, f"{host}:{port} unreachable: {exc}"


def _check_account_list(ctx: Any, acc_id: int | None, sdk_trd_env: Any) -> tuple[bool, str]:
    if not hasattr(ctx, "get_acc_list"):
        return False, "OpenSecTradeContext.get_acc_list unavailable"
    ret, data = ctx.get_acc_list()
    if ret != 0:
        return False, f"get_acc_list failed: {data}"
    if data is None or len(data) == 0:
        return False, "no account returned; check OpenD login"
    if acc_id is None:
        return True, "account list returned; set FUTU_ACC_ID before live trading"
    rows = data.to_dict("records") if hasattr(data, "to_dict") else list(data)
    matching_rows = [row for row in rows if str(row.get("acc_id", "")) == str(acc_id)]
    if not matching_rows:
        return False, f"FUTU_ACC_ID {acc_id} not found in OpenD account list"
    env_rows = [
        row for row in matching_rows if str(row.get("trd_env", sdk_trd_env)) == str(sdk_trd_env)
    ]
    if not env_rows:
        return False, f"FUTU_ACC_ID {acc_id} found, but not for selected env {sdk_trd_env}"
    return True, f"FUTU_ACC_ID {acc_id} found for selected env"


def _check_unlock(ctx: Any, unlock_password: str | None) -> tuple[bool, str]:
    if not unlock_password:
        return False, "FUTU_UNLOCK_PASSWORD is required unless --skip-unlock is used"
    if not hasattr(ctx, "unlock_trade"):
        return False, "OpenSecTradeContext.unlock_trade unavailable"
    ret, data = ctx.unlock_trade(unlock_password)
    if ret != 0:
        return False, f"unlock_trade failed: {data}"
    return True, "trade unlock ok"


def _safe_details(details: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in details.items()
        if not any(token in key.lower() for token in SENSITIVE_DETAIL_KEYS)
    }


def _to_int(value: str | None, key: str) -> int:
    try:
        return int(value or "")
    except ValueError as exc:
        raise ValueError(f"{key} must be an integer") from exc
