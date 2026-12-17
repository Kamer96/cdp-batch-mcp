"""Safety-first browser automation guardrails.

Provides three composable, zero-dependency enforcement layers:

1. ``PrivacyShield``: Blocks password managers, sensitive banking/wallet URLs,
   and payment checkouts by default (with configurable allow/deny lists).
2. ``HumanGate``: Detects CAPTCHAs, anti-bot challenges, and payment/2FA
   handoffs and immediately halts automation without ever attempting to bypass
   or solve them.
3. ``SubmitGuard``: Optional safe mode (``allow_submit=False``) that intercepts
   form submissions, checkout/payment buttons, and destructive actions unless
   explicitly approved.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

ALLOWED_NAV_SCHEMES = frozenset({"http", "https", "about"})

DEFAULT_PASSWORD_MANAGER_PATTERNS: tuple[str, ...] = (
    "1password",
    "bitwarden",
    "keepass",
    "dashlane",
    "lastpass",
    "nordpass",
    "keepersecurity",
    "pass.proton.me",
    "proton.me/pass",
    "enpass",
    "roboform",
    "chrome://settings/passwords",
    "edge://settings/passwords",
)

DEFAULT_BANKING_PAYMENT_PATTERNS: tuple[str, ...] = (
    "checkout.stripe.com",
    "billing.stripe.com",
    "paypal.com/checkout",
    "paypal.com/cgi-bin",
    "paypal.com/myaccount",
    "pay.google.com",
    "checkout.shopify.com",
    "/checkout/payment",
    "/billing/payment",
    "online-banking",
    "onlinebanking",
    "netbanking",
    "ebanking",
    "ibanking",
    "bankofamerica.com",
    "chase.com",
    "wellsfargo.com",
    "citibank.com",
    "hsbc.com",
    "barclays.co.uk",
    "revolut.com/app",
    "wise.com/user",
    "coinbase.com",
    "binance.com",
    "kraken.com",
    "metamask",
    "/wallet/",
    "wallet.",
    "seed-phrase",
    "recovery-phrase",
)

DEFAULT_CAPTCHA_PATTERNS: tuple[str, ...] = (
    "recaptcha",
    "google.com/recaptcha",
    "g-recaptcha",
    "hcaptcha",
    "js.hcaptcha.com",
    "challenges.cloudflare.com",
    "cf-turnstile",
    "turnstile",
    "verify you are human",
    "confirm you are human",
    "are you a robot",
    "arkoselabs",
    "funcaptcha",
    "altcha",
    "geetest",
    "datadome",
    "perimeterx",
    "px-captcha",
    "captcha-delivery",
)

DEFAULT_HUMAN_HANDOFF_PAYMENT_PATTERNS: tuple[str, ...] = (
    "checkout.stripe.com",
    "paypal.com/checkout",
    "3d-secure",
    "3ds2",
    "enter verification code",
    "two-factor authentication",
    "one-time passcode",
    "confirm payment",
    "complete purchase",
    "place your order",
)

DEFAULT_SENSITIVE_ACTION_KEYWORDS: tuple[str, ...] = (
    "submit",
    "pay",
    "pay now",
    "purchase",
    "checkout",
    "buy now",
    "place order",
    "confirm order",
    "complete order",
    "delete",
    "delete account",
    "remove account",
    "destroy",
    "transfer",
    "wire transfer",
    "send money",
    "revoke",
    "publish",
)

HUMAN_GATE_PROBE_JS = r"""(() => {
  const widgetSelectors = [
    '.g-recaptcha',
    '#recaptcha',
    'iframe[src*="recaptcha"]',
    '.h-captcha',
    'iframe[src*="hcaptcha"]',
    '.cf-turnstile',
    'iframe[src*="challenges.cloudflare.com"]',
    'iframe[src*="arkoselabs"]',
    'altcha-widget',
    '[data-sitekey]'
  ];
  const matchedSelectors = [];
  for (const sel of widgetSelectors) {
    try {
      if (document.querySelector(sel)) {
        matchedSelectors.push(sel);
      }
    } catch (_err) {
      // Ignore selector syntax errors in exotic documents
    }
  }
  const iframeSrcs = Array.from(document.querySelectorAll('iframe'))
    .map((el) => (el.getAttribute('src') || '').slice(0, 240))
    .filter(Boolean)
    .slice(0, 20);
  const bodyText = ((document.body && document.body.innerText) || '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 2000);
  return {
    url: String(window.location && window.location.href || ''),
    title: String(document.title || ''),
    text: bodyText,
    selectors: matchedSelectors,
    iframe_srcs: iframeSrcs
  };
})()"""


@dataclass(frozen=True)
class SafetyDecision:
    """Result of evaluating a URL, page probe, or browser action."""

    allowed: bool
    code: str
    reason: str
    category: str = ""
    human_gate_detected: bool = False
    matched_rule: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "code": self.code,
            "reason": self.reason,
            "category": self.category,
            "human_gate_detected": self.human_gate_detected,
            "matched_rule": self.matched_rule,
        }


def _match_any(haystack: str, patterns: Sequence[str]) -> str:
    lowered = haystack.lower()
    for pattern in patterns:
        needle = pattern.lower().strip()
        if needle and needle in lowered:
            return pattern
    return ""


class PrivacyShield:
    """Blocks password managers, banking portals, and payment checkouts by default."""

    def __init__(
        self,
        *,
        allow_patterns: Sequence[str] = (),
        deny_patterns: Sequence[str] = (),
        block_password_managers: bool = True,
        block_banking_and_payments: bool = True,
    ) -> None:
        self.allow_patterns = tuple(p.strip() for p in allow_patterns if p and p.strip())
        self.deny_patterns = tuple(p.strip() for p in deny_patterns if p and p.strip())
        self.block_password_managers = block_password_managers
        self.block_banking_and_payments = block_banking_and_payments

    def check_url(self, url: str, title: str = "") -> SafetyDecision:
        """Evaluate whether automation is permitted on ``url`` (and optional ``title``)."""
        cleaned_url = (url or "").strip()
        cleaned_title = (title or "").strip()
        combined = f"{cleaned_url} {cleaned_title}"

        custom_deny = _match_any(combined, self.deny_patterns)
        if custom_deny:
            return SafetyDecision(
                allowed=False,
                code="privacy_blocked",
                category="custom_deny",
                reason=f"Blocked by custom PrivacyShield deny rule: {custom_deny!r}",
                matched_rule=custom_deny,
            )

        explicit_allow = _match_any(cleaned_url, self.allow_patterns)
        if explicit_allow:
            return SafetyDecision(
                allowed=True,
                code="ok",
                category="allowlisted",
                reason=f"Explicitly allowlisted by PrivacyShield rule: {explicit_allow!r}",
                matched_rule=explicit_allow,
            )

        if cleaned_url:
            parsed = urlsplit(cleaned_url)
            scheme = parsed.scheme.lower()
            if scheme and scheme not in ALLOWED_NAV_SCHEMES:
                return SafetyDecision(
                    allowed=False,
                    code="privacy_blocked",
                    category="disallowed_scheme",
                    reason=(
                        f"Blocked URL scheme {scheme!r}; only http, https, and about:blank "
                        "are permitted by default."
                    ),
                    matched_rule=scheme,
                )

        if self.block_password_managers:
            pm_hit = _match_any(combined, DEFAULT_PASSWORD_MANAGER_PATTERNS)
            if pm_hit:
                return SafetyDecision(
                    allowed=False,
                    code="privacy_blocked",
                    category="password_manager",
                    reason=(
                        f"PrivacyShield blocked password-manager context matching {pm_hit!r}. "
                        "Automation refuses to read or interact with credential vaults."
                    ),
                    matched_rule=pm_hit,
                )

        if self.block_banking_and_payments:
            bank_hit = _match_any(combined, DEFAULT_BANKING_PAYMENT_PATTERNS)
            if bank_hit:
                return SafetyDecision(
                    allowed=False,
                    code="privacy_blocked",
                    category="banking_or_payment",
                    reason=(
                        f"PrivacyShield blocked sensitive banking/payment context matching "
                        f"{bank_hit!r}. Handle financial sessions directly as a human."
                    ),
                    matched_rule=bank_hit,
                )

        return SafetyDecision(
            allowed=True,
            code="ok",
            category="safe",
            reason="URL passed PrivacyShield checks.",
        )


class HumanGate:
    """Detects CAPTCHAs and checkout/verification gates and halts for human handoff."""

    def __init__(
        self,
        *,
        captcha_patterns: Sequence[str] = DEFAULT_CAPTCHA_PATTERNS,
        payment_patterns: Sequence[str] = DEFAULT_HUMAN_HANDOFF_PAYMENT_PATTERNS,
    ) -> None:
        self.captcha_patterns = tuple(captcha_patterns)
        self.payment_patterns = tuple(payment_patterns)

    def inspect(
        self,
        *,
        url: str = "",
        title: str = "",
        text: str = "",
        selectors: Sequence[str] = (),
        iframe_srcs: Sequence[str] = (),
    ) -> SafetyDecision:
        """Inspect page metadata for CAPTCHAs or human-verification/checkout gates."""
        if selectors:
            first_sel = str(selectors[0])
            return SafetyDecision(
                allowed=False,
                code="human_gate_detected",
                category="captcha",
                human_gate_detected=True,
                matched_rule=first_sel,
                reason=(
                    f"HumanGate detected anti-bot/CAPTCHA element ({first_sel}). "
                    "Automation halted immediately; complete verification manually."
                ),
            )

        combined = " ".join(part for part in (url, title, text, " ".join(iframe_srcs)) if part)

        captcha_hit = _match_any(combined, self.captcha_patterns)
        if captcha_hit:
            return SafetyDecision(
                allowed=False,
                code="human_gate_detected",
                category="captcha",
                human_gate_detected=True,
                matched_rule=captcha_hit,
                reason=(
                    f"HumanGate detected CAPTCHA/challenge signal ({captcha_hit!r}). "
                    "Automation never bypasses human challenges; hand off to a human."
                ),
            )

        payment_hit = _match_any(combined, self.payment_patterns)
        if payment_hit:
            return SafetyDecision(
                allowed=False,
                code="human_gate_detected",
                category="payment_or_verification",
                human_gate_detected=True,
                matched_rule=payment_hit,
                reason=(
                    f"HumanGate detected payment/verification handoff ({payment_hit!r}). "
                    "Automation halted so a human can review and confirm."
                ),
            )

        return SafetyDecision(
            allowed=True,
            code="ok",
            category="clear",
            reason="No CAPTCHA or human verification gate detected.",
        )


class SubmitGuard:
    """Prevents unapproved form submissions and destructive/payment clicks."""

    def __init__(
        self,
        *,
        sensitive_keywords: Sequence[str] = DEFAULT_SENSITIVE_ACTION_KEYWORDS,
    ) -> None:
        self.sensitive_keywords = tuple(sensitive_keywords)

    def check_action(
        self,
        op: str,
        *,
        selector: str = "",
        label: str = "",
        element_type: str = "",
        tag: str = "",
        in_form: bool = False,
        key: str = "",
        allow_submit: bool = False,
    ) -> SafetyDecision:
        """Return whether a click/key action is permitted under SubmitGuard."""
        if allow_submit:
            return SafetyDecision(
                allowed=True,
                code="ok",
                category="submit_approved",
                reason="SubmitGuard bypassed via explicit allow_submit=True.",
            )

        norm_op = (op or "").lower().strip()
        norm_type = (element_type or "").lower().strip()
        norm_tag = (tag or "").lower().strip()
        norm_key = (key or "").lower().strip()

        if norm_op == "key" and norm_key in ("enter", "return") and in_form:
            return SafetyDecision(
                allowed=False,
                code="submit_blocked",
                category="submit_guard",
                matched_rule="key:Enter",
                reason=(
                    "SubmitGuard blocked pressing Enter inside a form while allow_submit=False. "
                    "Re-run with allow_submit=True after user approval."
                ),
            )

        if norm_op in ("click", "dblclick"):
            if norm_type == "submit":
                return SafetyDecision(
                    allowed=False,
                    code="submit_blocked",
                    category="submit_guard",
                    matched_rule='type="submit"',
                    reason=(
                        'SubmitGuard blocked clicking a type="submit" control while '
                        "allow_submit=False. Re-run with allow_submit=True after user approval."
                    ),
                )

            if norm_tag == "button" and in_form and norm_type in ("", "submit"):
                return SafetyDecision(
                    allowed=False,
                    code="submit_blocked",
                    category="submit_guard",
                    matched_rule="form_default_submit_button",
                    reason=(
                        "SubmitGuard blocked clicking a form submit button while "
                        "allow_submit=False. Re-run with allow_submit=True after user approval."
                    ),
                )

            combined = f"{selector} {label}".strip()
            keyword_hit = _match_any(combined, self.sensitive_keywords)
            if keyword_hit:
                return SafetyDecision(
                    allowed=False,
                    code="submit_blocked",
                    category="submit_guard",
                    matched_rule=keyword_hit,
                    reason=(
                        f"SubmitGuard blocked potentially irreversible action matching "
                        f"{keyword_hit!r} while allow_submit=False. Re-run with "
                        "allow_submit=True after user approval."
                    ),
                )

        return SafetyDecision(
            allowed=True,
            code="ok",
            category="safe",
            reason="Action passed SubmitGuard checks.",
        )


class SafetyPolicy:
    """Combined Safety-First facade (PrivacyShield + HumanGate + SubmitGuard)."""

    def __init__(
        self,
        *,
        privacy: PrivacyShield | None = None,
        human_gate: HumanGate | None = None,
        submit_guard: SubmitGuard | None = None,
        default_allow_submit: bool = False,
    ) -> None:
        self.privacy = privacy or PrivacyShield()
        self.human_gate = human_gate or HumanGate()
        self.submit_guard = submit_guard or SubmitGuard()
        self.default_allow_submit = default_allow_submit

    def check_page(
        self,
        *,
        url: str = "",
        title: str = "",
        text: str = "",
        selectors: Sequence[str] = (),
        iframe_srcs: Sequence[str] = (),
    ) -> SafetyDecision:
        """Run PrivacyShield followed by HumanGate on a URL/page probe."""
        privacy_res = self.privacy.check_url(url, title=title)
        if not privacy_res.allowed:
            return privacy_res
        return self.human_gate.inspect(
            url=url,
            title=title,
            text=text,
            selectors=selectors,
            iframe_srcs=iframe_srcs,
        )

    def summary(self) -> dict[str, Any]:
        return {
            "privacy_shield": {
                "block_password_managers": self.privacy.block_password_managers,
                "block_banking_and_payments": self.privacy.block_banking_and_payments,
                "allow_patterns": list(self.privacy.allow_patterns),
                "deny_patterns": list(self.privacy.deny_patterns),
            },
            "human_gate": {
                "enabled": True,
                "bypass_supported": False,
            },
            "submit_guard": {
                "default_allow_submit": self.default_allow_submit,
            },
        }
