"""Tests for PrivacyShield JSON config loading and CLI wiring."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cdp_batch_mcp.cli import main
from cdp_batch_mcp.privacy_config import (
    PrivacyShieldConfigError,
    load_privacy_shield_config,
)
from cdp_batch_mcp.safety import SafetyPolicy


def _write(tmp_path: Path, payload: object) -> Path:
    path = tmp_path / "privacy.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_allow_and_deny_patterns(tmp_path: Path) -> None:
    shield = load_privacy_shield_config(
        _write(
            tmp_path,
            {
                "allow_patterns": ["Intranet.Example.com"],
                "deny_patterns": ["social.example.com"],
            },
        )
    )
    policy = SafetyPolicy(privacy_shield=shield)
    assert policy.check_page(url="https://intranet.example.com/bank/login").allowed
    assert not policy.check_page(url="https://social.example.com/feed").allowed


def test_defaults_kept_without_replace(tmp_path: Path) -> None:
    shield = load_privacy_shield_config(_write(tmp_path, {}))
    policy = SafetyPolicy(privacy_shield=shield)
    assert not policy.check_page(url="https://my.1password.com/vault").allowed


def test_replace_defaults_disables_category_blocks(tmp_path: Path) -> None:
    shield = load_privacy_shield_config(
        _write(tmp_path, {"replace_defaults": True})
    )
    policy = SafetyPolicy(privacy_shield=shield)
    assert policy.check_page(url="https://my.1password.com/vault").allowed


def test_replace_defaults_can_reenable_one_category(tmp_path: Path) -> None:
    shield = load_privacy_shield_config(
        _write(
            tmp_path,
            {"replace_defaults": True, "block_password_managers": True},
        )
    )
    policy = SafetyPolicy(privacy_shield=shield)
    assert not policy.check_page(url="https://my.1password.com/vault").allowed


@pytest.mark.parametrize(
    "payload",
    [
        {"allow_pattern": []},
        {"allow_patterns": "intranet.example.com"},
        {"deny_patterns": [""]},
        {"deny_patterns": [42]},
        {"replace_defaults": "yes"},
        [],
    ],
)
def test_invalid_config_rejected(tmp_path: Path, payload: object) -> None:
    with pytest.raises(PrivacyShieldConfigError):
        load_privacy_shield_config(_write(tmp_path, payload))


def test_malformed_json_rejected(tmp_path: Path) -> None:
    path = tmp_path / "privacy.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(PrivacyShieldConfigError, match="invalid JSON"):
        load_privacy_shield_config(path)


def test_missing_file_rejected(tmp_path: Path) -> None:
    with pytest.raises(PrivacyShieldConfigError, match="cannot read"):
        load_privacy_shield_config(tmp_path / "missing.json")


def test_cli_safety_check_uses_config(tmp_path: Path) -> None:
    config = _write(tmp_path, {"deny_patterns": ["social.example.com"]})
    assert main(["safety-check", "https://example.com", "--privacy-config", str(config)]) == 0
    assert (
        main(
            [
                "safety-check",
                "https://social.example.com",
                "--privacy-config",
                str(config),
            ]
        )
        == 2
    )


def test_cli_safety_check_bad_config_is_clear_error(tmp_path: Path) -> None:
    assert (
        main(
            [
                "safety-check",
                "https://example.com",
                "--privacy-config",
                str(tmp_path / "missing.json"),
            ]
        )
        == 2
    )
