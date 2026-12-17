# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `0.1.x` | Yes |

## Security Model & Boundaries

`cdp-batch-mcp` is designed with strict default guardrails:

- **Zero runtime dependencies**: Only the Python 3.10+ standard library is required at runtime, minimizing supply-chain surface area.
- **Loopback-only CDP by default**: Discovery and WebSocket sessions restrict CDP endpoints to loopback addresses (`127.0.0.1`, `localhost`, `::1`) unless `allow_remote=True` is explicitly set in Python code.
- **HTTP-only discovery**: `/json/version` and `/json/list` use an HTTP-only `urllib.request` opener and explicitly reject non-HTTP schemes.
- **No `eval` or `exec`**: Parameterized macros use strict regex placeholder substitution (`{{param}}`) and slug validation to prevent path traversal and code injection.
- **PrivacyShield, HumanGate, and SubmitGuard**: Password managers, banking/payment checkouts, CAPTCHAs/anti-bot challenges, and unapproved form submissions are blocked or halted for human handoff by default.
- **Password redaction**: `input[type="password"]` values are redacted to `"[REDACTED]"` before leaving the browser DOM.

## Reporting a Vulnerability

Please **do not** disclose security vulnerabilities in public GitHub issues.

Instead, report vulnerabilities privately via GitHub Security Advisories:

- https://github.com/Kamer96/cdp-batch-mcp/security/advisories/new

Include:
1. A clear description of the vulnerability and impact.
2. Minimal reproduction steps or a proof-of-concept test case.
3. Suggested remediation, if available.

We aim to acknowledge reports within 72 hours and coordinate a fix before public disclosure.
