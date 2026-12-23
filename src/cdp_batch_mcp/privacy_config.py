"""JSON config loading for PrivacyShield allow/deny rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cdp_batch_mcp.safety import PrivacyShield

__all__ = ["PrivacyShieldConfigError", "load_privacy_shield_config"]

_KEYS = frozenset(
    {
        "allow_patterns",
        "deny_patterns",
        "replace_defaults",
        "block_password_managers",
        "block_banking_and_payments",
    }
)


class PrivacyShieldConfigError(ValueError):
    """Raised when a PrivacyShield JSON config file is missing or invalid."""


def _patterns(data: dict[str, Any], key: str, path: Path) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list):
        raise PrivacyShieldConfigError(f"{path}: '{key}' must be a list of strings")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise PrivacyShieldConfigError(
                f"{path}: '{key}' entries must be non-empty strings"
            )
        pattern = item.strip().lower()
        if pattern not in result:
            result.append(pattern)
    return tuple(result)


def _bool(data: dict[str, Any], key: str, default: bool, path: Path) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise PrivacyShieldConfigError(f"{path}: '{key}' must be a boolean")
    return value


def load_privacy_shield_config(path: str | Path) -> PrivacyShield:
    """Load PrivacyShield rules from a JSON file, failing loudly on bad input.

    ``replace_defaults: true`` disables the built-in password-manager and
    banking/payment category blocks unless they are explicitly re-enabled
    with ``block_password_managers`` / ``block_banking_and_payments``.
    Unknown keys are rejected so typos cannot silently weaken the shield.
    """
    config_path = Path(path)
    try:
        raw = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PrivacyShieldConfigError(
            f"cannot read privacy config {config_path}: {exc.strerror or exc}"
        ) from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PrivacyShieldConfigError(
            f"{config_path}: invalid JSON: {exc.msg} (line {exc.lineno})"
        ) from exc
    if not isinstance(data, dict):
        raise PrivacyShieldConfigError(f"{config_path}: top level must be a JSON object")
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise PrivacyShieldConfigError(f"{config_path}: unknown key(s): {', '.join(unknown)}")
    replace = _bool(data, "replace_defaults", False, config_path)
    return PrivacyShield(
        allow_patterns=_patterns(data, "allow_patterns", config_path),
        deny_patterns=_patterns(data, "deny_patterns", config_path),
        block_password_managers=_bool(
            data, "block_password_managers", not replace, config_path
        ),
        block_banking_and_payments=_bool(
            data, "block_banking_and_payments", not replace, config_path
        ),
    )
