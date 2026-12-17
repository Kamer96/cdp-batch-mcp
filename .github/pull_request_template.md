## Summary

<!-- Describe what this pull request changes and why. -->

## Related Issue

Closes #

## Verification

- [ ] `pytest -q` passes (100%)
- [ ] `ruff check src tests` reports 0 errors
- [ ] `bandit -r src -q` reports 0 findings
- [ ] `gitleaks detect --source . --no-git` reports 0 findings
- [ ] `pyproject.toml` still has `dependencies = []` (Python 3.10+ stdlib only)
- [ ] Safety-First guardrails (`PrivacyShield`, `HumanGate`, `SubmitGuard`) are preserved and not weakened
- [ ] No stdout pollution introduced in the stdio MCP server path
