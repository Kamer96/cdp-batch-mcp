"""Tests for PrivacyShield, HumanGate, SubmitGuard, and SafetyPolicy."""

from __future__ import annotations

import pytest

from cdp_batch_mcp.safety import HumanGate, PrivacyShield, SafetyPolicy, SubmitGuard


@pytest.mark.parametrize(
    "url",
    [
        "https://my.1password.com/vaults",
        "https://vault.bitwarden.com/#/login",
        "https://app.dashlane.com/credentials",
        "https://keepass.info/vault",
        "https://pass.proton.me/",
    ],
)
def test_privacy_shield_blocks_password_managers(url: str) -> None:
    shield = PrivacyShield()
    decision = shield.check_url(url)
    assert not decision.allowed
    assert decision.code == "privacy_blocked"
    assert decision.category == "password_manager"


@pytest.mark.parametrize(
    "url",
    [
        "https://checkout.stripe.com/c/pay/cs_test_123",
        "https://www.paypal.com/checkoutnow?token=abc",
        "https://portal.example-bank.com/online-banking/transfer",
        "https://www.coinbase.com/wallet/send",
        "https://wallet.example.org/keys",
    ],
)
def test_privacy_shield_blocks_banking_and_checkout(url: str) -> None:
    shield = PrivacyShield()
    decision = shield.check_url(url)
    assert not decision.allowed
    assert decision.code == "privacy_blocked"
    assert decision.category == "banking_or_payment"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "chrome://settings/passwords",
    ],
)
def test_privacy_shield_blocks_disallowed_schemes(url: str) -> None:
    shield = PrivacyShield()
    decision = shield.check_url(url)
    assert not decision.allowed
    assert decision.code == "privacy_blocked"


def test_privacy_shield_allow_and_deny_customization() -> None:
    shield = PrivacyShield(
        allow_patterns=("https://staging.example.test/wallet/",),
        deny_patterns=("internal-admin.example",),
    )
    ok_staging = shield.check_url("https://staging.example.test/wallet/demo")
    assert ok_staging.allowed
    assert ok_staging.category == "allowlisted"

    blocked_custom = shield.check_url("https://internal-admin.example/panel")
    assert not blocked_custom.allowed
    assert blocked_custom.category == "custom_deny"

    ok_public = shield.check_url("https://docs.python.org/3/library/asyncio.html")
    assert ok_public.allowed


@pytest.mark.parametrize(
    ("kwargs", "expected_cat"),
    [
        ({"url": "https://challenges.cloudflare.com/cdn-cgi/challenge"}, "captcha"),
        ({"text": "Please verify you are human before continuing."}, "captcha"),
        ({"iframe_srcs": ["https://www.google.com/recaptcha/api2/anchor"]}, "captcha"),
        ({"iframe_srcs": ["https://js.hcaptcha.com/1/api.js"]}, "captcha"),
        ({"selectors": [".cf-turnstile"]}, "captcha"),
        ({"text": "Complete ArkoseLabs FunCaptcha verification"}, "captcha"),
        ({"selectors": ["altcha-widget"]}, "captcha"),
        (
            {"text": "Enter verification code to confirm payment via 3d-secure"},
            "payment_or_verification",
        ),
    ],
)
def test_human_gate_detects_captchas_and_payment_handoffs(
    kwargs: dict[str, object],
    expected_cat: str,
) -> None:
    gate = HumanGate()
    decision = gate.inspect(**kwargs)  # type: ignore[arg-type]
    assert not decision.allowed
    assert decision.human_gate_detected is True
    assert decision.code == "human_gate_detected"
    assert decision.category == expected_cat


def test_human_gate_allows_normal_pages() -> None:
    gate = HumanGate()
    decision = gate.inspect(
        url="https://docs.example.test/getting-started",
        title="Getting Started",
        text="Welcome to the developer documentation.",
    )
    assert decision.allowed
    assert decision.human_gate_detected is False


def test_submit_guard_blocks_and_allows_explicit_approval() -> None:
    guard = SubmitGuard()

    # type="submit" blocked by default
    blocked_submit = guard.check_action(
        "click", selector="#go", element_type="submit", tag="button"
    )
    assert not blocked_submit.allowed
    assert blocked_submit.code == "submit_blocked"

    # Default <button> inside <form> blocked
    blocked_form_btn = guard.check_action("click", selector="#btn", tag="button", in_form=True)
    assert not blocked_form_btn.allowed

    # Sensitive destructive/payment label blocked even outside form
    blocked_delete = guard.check_action("click", selector="#danger", label="Delete Account")
    assert not blocked_delete.allowed

    blocked_pay = guard.check_action("click", selector="#go", label="Pay Now")
    assert not blocked_pay.allowed

    # Enter inside form blocked
    blocked_enter = guard.check_action("key", key="Enter", in_form=True)
    assert not blocked_enter.allowed

    # Benign non-submit click allowed
    ok_preview = guard.check_action(
        "click",
        selector="#btn-preview",
        label="Refresh preview",
        element_type="button",
        tag="button",
    )
    assert ok_preview.allowed

    # Explicit allow_submit=True overrides SubmitGuard
    approved = guard.check_action(
        "click", selector="#go", element_type="submit", tag="button", allow_submit=True
    )
    assert approved.allowed


def test_safety_policy_combines_layers_and_reports_summary() -> None:
    policy = SafetyPolicy()
    res = policy.check_page(url="https://example.test/login", text="Please verify you are human")
    assert not res.allowed
    assert res.human_gate_detected is True

    summary = policy.summary()
    assert summary["human_gate"]["bypass_supported"] is False
    assert summary["submit_guard"]["default_allow_submit"] is False
