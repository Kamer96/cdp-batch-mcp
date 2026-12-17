# Contributing to `cdp-batch-mcp`

Thank you for your interest in contributing to `cdp-batch-mcp`!

## Core Engineering Principles

1. **Zero Runtime Dependencies**: `pyproject.toml` must keep `dependencies = []` and support Python `>=3.10` using only the Python standard library.
2. **Trust & Safety First**: We do **not** accept pull requests that weaken `PrivacyShield`, bypass `HumanGate` (CAPTCHA/anti-bot/2FA/payment challenges), add browser stealth/fingerprint-spoofing code, or introduce hidden-window / OS-level input-hook behavior.
3. **Honest Benchmarks**: All performance measurements must be reproducible offline with real measured timings, protocol round-trips, and serialized byte counts—never hardcoded multipliers.
4. **Clean Stdio Transport**: Never write debug logs or `print()` output to `stdout` in the MCP server path; all diagnostics belong on `stderr`.

## Local Setup

```bash
git clone https://github.com/Kamer96/cdp-batch-mcp.git
cd cdp-batch-mcp
python -m pip install -e ".[dev]"
```

Or with `uv`:

```bash
uv pip install -e ".[dev]"
```

## Verification Checklist Before Opening a PR

Run all checks locally and ensure zero errors:

```bash
pytest -q
ruff check src tests
bandit -r src -q
gitleaks detect --source . --no-git
python -m cdp_batch_mcp benchmark --json
```

## Submitting Changes

1. Pick an existing issue (see [GOOD_FIRST_ISSUES.md](GOOD_FIRST_ISSUES.md)) or open a new issue to discuss design changes first.
2. Create a focused branch (`feat/...`, `fix/...`, `docs/...`).
3. Include unit and loopback integration tests for every behavioral change.
4. Fill out the pull request template completely.
