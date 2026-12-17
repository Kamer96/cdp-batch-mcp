<!-- mcp-name: io.github.Kamer96/cdp-batch-mcp -->

# cdp-batch-mcp

[![CI](https://github.com/Kamer96/cdp-batch-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/Kamer96/cdp-batch-mcp/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/cdp-batch-mcp.svg)](https://pypi.org/project/cdp-batch-mcp/)
[![Glama MCP Score](https://glama.ai/mcp/servers/Kamer96/cdp-batch-mcp/badges/score.svg)](https://glama.ai/mcp/servers/Kamer96/cdp-batch-mcp)
[![License: MIT](https://img.shields.io/badge/License-MIT-4bdfc0.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab.svg)](pyproject.toml)
[![Runtime Dependencies: 0](https://img.shields.io/badge/Runtime%20Dependencies-0-4bdfc0.svg)](pyproject.toml)
[![MCP: stdio JSON-RPC 2.0](https://img.shields.io/badge/MCP-stdio%20JSON--RPC%202.0-101c2e.svg)](server.json)

**Zero-dependency, safety-first Chrome DevTools Protocol (CDP) batching and compact delta-snapshot MCP server for AI coding agents.**

`cdp-batch-mcp` talks directly to a locally running Chromium/Chrome DevTools endpoint over a pure Python 3.10+ stdlib RFC 6455 WebSocket client and serves 7 focused tools over pure-stdlib stdio JSON-RPC 2.0. Because `dependencies = []`, `uvx cdp-batch-mcp serve` installs in under a second across Linux, macOS, and Windows with no Playwright, Selenium, or Node.js runtime required.

![Reproducible Local Loopback Benchmark](https://raw.githubusercontent.com/Kamer96/cdp-batch-mcp/main/docs/benchmark.svg)

---

## Why `cdp-batch-mcp`?

- **Single-socket declarative batching (`cdp_batch`)**: Execute up to 14 browser operations (`navigate`, `wait_selector`, `click`, `dblclick`, `fill`, `type`, `key`, `check`, `uncheck`, `select_option`, `scroll`, `extract`, `assert`, `sleep`) over one persistent CDP WebSocket instead of re-opening connections and burning a full LLM round-trip per click.
- **Zero-screenshot semantic search & Compact Delta Snapshots (`cdp_find`, `cdp_snapshot`)**: Extract interactive DOM controls without base64 screenshot bloat, automatically redact `input[type="password"]` values in-browser, and pass `only_changed=true` to receive only `added` / `changed` / `removed` nodes per `tab_id`.
- **Parameterized JSON macros (`cdp_macro`)**: Save repeatable multi-step workflows with safe `{{param}}` substitution (zero `eval`/`exec`; missing parameters raise clean validation errors).
- **Safety-First by default**: Built-in `PrivacyShield`, `HumanGate`, and `SubmitGuard` layers enforce clear ethical boundaries before actions execute.
- **Zero runtime dependencies**: Pure Python 3.10+ standard library only (`asyncio`, `urllib.request`, `json`, `hashlib`, `struct`).

---

## Quickstart

### 1. Start Chrome / Chromium with a loopback DevTools port

Launch a dedicated local browser profile bound strictly to loopback (`127.0.0.1`):

```bash
# macOS
/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome \
  --remote-debugging-port=9222 \
  --remote-debugging-address=127.0.0.1 \
  --user-data-dir=/tmp/cdp-batch-chrome-profile

# Linux
google-chrome \
  --remote-debugging-port=9222 \
  --remote-debugging-address=127.0.0.1 \
  --user-data-dir=/tmp/cdp-batch-chrome-profile

# Windows (PowerShell)
& "$env:ProgramFiles\Google\Chrome\Application\chrome.exe" `
  --remote-debugging-port=9222 `
  --remote-debugging-address=127.0.0.1 `
  --user-data-dir="$env:TEMP\cdp-batch-chrome-profile"
```

### 2. Connect to your MCP client (one-liners)

**Claude Code:**

```bash
claude mcp add cdp-batch -e CDP_BATCH_HOST=127.0.0.1 -e CDP_BATCH_PORT=9222 -- uvx cdp-batch-mcp serve
```

**Codex CLI:**

```bash
codex mcp add cdp-batch --env CDP_BATCH_HOST=127.0.0.1 --env CDP_BATCH_PORT=9222 -- uvx cdp-batch-mcp serve
```

**Cursor (`.cursor/mcp.json`):**

```json
{
  "mcpServers": {
    "cdp-batch": {
      "command": "uvx",
      "args": ["cdp-batch-mcp", "serve"],
      "env": {
        "CDP_BATCH_HOST": "127.0.0.1",
        "CDP_BATCH_PORT": "9222"
      }
    }
  }
}
```

You can also print any client snippet at any time with:

```bash
cdp-batch-mcp setup claude-code
cdp-batch-mcp setup codex
cdp-batch-mcp setup cursor
```

### 3. Reproduce the local benchmark offline (<2s)

No live Chrome instance or internet access is required to run the loopback benchmark:

```bash
uvx cdp-batch-mcp benchmark --svg docs/benchmark.svg
```

Or run an offline safety check from the CLI:

```bash
cdp-batch-mcp safety-check "https://checkout.stripe.com/c/pay/cs_test"
```

### 4. Inspect on Glama & Official MCP Registry

`cdp-batch-mcp` is listed in the [Official MCP Registry](https://registry.modelcontextprotocol.io/v0/servers?search=cdp-batch-mcp) (`io.github.Kamer96/cdp-batch-mcp`) and on [Glama MCP Servers](https://glama.ai/mcp/servers/Kamer96/cdp-batch-mcp), where you can:
- browse the server's 7 tools and review its quality score,
- test the server online using [MCP Inspector](https://glama.ai/mcp/inspector).

---

## MCP Tools Reference

`cdp-batch-mcp` exposes 7 focused tools over stdio JSON-RPC 2.0:

| Tool | Purpose |
| :--- | :--- |
| `cdp_tabs` | List open CDP tabs via `/json/list` with `safety_allowed` annotations. |
| `cdp_snapshot` | Capture a zero-screenshot semantic snapshot or a compact per-tab delta diff (`only_changed=true`). |
| `cdp_find` | Rank interactive controls by `query`, ARIA `role`, HTML `tag`, `text`, or CSS `selector`. |
| `cdp_batch` | Execute up to 14 declarative operations over one persistent CDP WebSocket with raw telemetry. |
| `cdp_macro` | Manage and run persisted parameterized JSON macros (`list`, `save`, `get`, `delete`, `render`, `run`). |
| `cdp_safety_check` | Evaluate any URL, text snippet, or action against `PrivacyShield`, `HumanGate`, and `SubmitGuard` offline. |
| `cdp_status` | Inspect server version, CDP reachability, tracked delta tabs, saved macro count, and active safety policy. |

### Declarative Batch Operations (`cdp_batch`)

| Op | Key Fields | Behavior |
| :--- | :--- | :--- |
| `navigate` | `url` | Checks `PrivacyShield` + `HumanGate` before & after `Page.navigate`. |
| `wait_selector` | `selector`, `timeout_ms`, `visible` | Waits for selector presence (and optional visibility). |
| `click` | `selector` or `x`, `y` | Scrolls into view and clicks; guarded by `SubmitGuard`. |
| `dblclick` | `selector` or `x`, `y` | Double-clicks element; guarded by `SubmitGuard`. |
| `fill` | `selector`, `value` | React/Vue-safe native prototype value setter + `input`/`change` events (UTF-8). |
| `type` | `text`, optional `selector` | Focuses element and inserts UTF-8 text via `Input.insertText`. |
| `key` | `key`, optional `selector` | Sends `Input.dispatchKeyEvent`; `Enter` inside forms guarded by `SubmitGuard`. |
| `check` | `selector` | Checks checkbox/radio and dispatches `input`/`change`. |
| `uncheck` | `selector` | Unchecks checkbox and dispatches `input`/`change`. |
| `select_option` | `selector`, `value` or `label` | Selects matching `<option>` and dispatches `input`/`change`. |
| `scroll` | `selector` or `x`/`y` or `delta_x`/`delta_y` | Scrolls element into view or scrolls window. |
| `extract` | `selector`, `attribute`, `save_as` | Extracts `text`, `value`, `href`, `innerHTML`, or attribute (passwords redacted). |
| `assert` | `selector`, `exists`, `text_contains`, `value_equals`, `checked`, `url_contains` | Verifies state and fails cleanly on mismatch. |
| `sleep` | `ms` | Non-blocking `asyncio.sleep` (capped at 30,000 ms). |

### Parameterized JSON Macro Example

```json
{
  "action": "save",
  "name": "update-profile",
  "description": "Fill user profile fields and verify preview",
  "defaults": { "region": "eu-west" },
  "steps": [
    { "op": "fill", "selector": "#full-name", "value": "{{full_name}}" },
    { "op": "select_option", "selector": "#region-select", "value": "{{region}}" },
    { "op": "click", "selector": "#btn-preview" },
    { "op": "extract", "selector": "#preview-summary", "save_as": "summary" }
  ]
}
```

Macros are stored as plain JSON files under `CDP_BATCH_STATE_DIR` (default: `~/.cdp-batch-mcp/macros/`).

---

## Safety-First Guarantees

`cdp-batch-mcp` is built for cooperative developer automation and explicitly refuses unsafe behavior:

1. **`PrivacyShield`** — Blocks password managers (`1password`, `bitwarden`, `keepass`, `dashlane`, `lastpass`, `pass.proton.me`, etc.), sensitive banking/wallet URLs, payment checkouts (`checkout.stripe.com`, `paypal.com/checkout`, etc.), and unsafe schemes (`file://`, `javascript:`, `chrome://settings/passwords`) by default. Supports explicit `allow_patterns` / `deny_patterns` for local staging environments.
2. **`HumanGate`** — Detects CAPTCHAs and anti-bot challenges (`reCAPTCHA`, `hCaptcha`, `Cloudflare Turnstile`, `ArkoseLabs`, `Altcha`, `"verify you are human"`, etc.) as well as 3D-Secure/OTP/payment confirmation handoffs. **It NEVER solves, clicks through, or bypasses them**—execution halts immediately and returns `human_gate_detected: true` with a clear handoff reason so a human can act directly.
3. **`SubmitGuard`** — Defaults to `allow_submit=false`, intercepting `type="submit"` controls, default `<button>` elements inside `<form>`, `Enter` inside forms, and buttons whose selector or accessible text matches sensitive irreversible actions (`pay`, `checkout`, `purchase`, `delete`, `transfer`, `publish`, etc.) unless the caller passes `allow_submit=true`.
4. **In-browser Password Redaction** — Both `cdp_snapshot` and `extract(attribute="value")` replace non-empty `input[type="password"]` values with `"[REDACTED]"` before serialization.
5. **Loopback-Only CDP by Default** — Discovery refuses non-loopback hosts (`127.0.0.1`, `localhost`, `::1`) unless explicitly opted in via code (`allow_remote=True`).

---

## Honest Scope & Known Limitations

- **Loopback benchmark vs. real websites**: `cdp-batch-mcp benchmark` measures real pure-stdlib RFC 6455 WebSocket handshakes, real CDP JSON-RPC round-trips, and real serialized snapshot/delta payload sizes against an in-process asyncio loopback mock server (40 DOM nodes, 25 steps). Real-world wall-clock latency on live websites is also bounded by page rendering, network round-trips, and layout shifts.
- **Not a stealth or anti-detection tool**: This project intentionally contains **zero** stealth patches, fingerprint spoofing, hidden-window cloaking, or CAPTCHA bypasses.
- **Single-tab focus per batch**: Each `cdp_batch` call targets one `tab_id`. Cross-tab workflows can switch `tab_id` between calls.
- **Shadow DOM / cross-origin iframes**: The built-in zero-dependency snapshot queries standard top-level document interactive elements (`document.querySelectorAll`); closed Shadow DOM roots and cross-origin iframes are intentionally outside same-document DOM access.
- **Local browser lifecycle**: `cdp-batch-mcp` attaches to a Chrome/Chromium instance that you start with `--remote-debugging-port`; it does not bundle or download browser binaries.

---

## Development & Verification

```bash
# Run unit, loopback CDP, stdio MCP, and CLI tests
pytest -q

# Lint (Python 3.10+ target)
ruff check src tests

# Static security audit & secret scan
bandit -r src -q
gitleaks detect --source . --no-git

# Re-run reproducible offline benchmark and regenerate SVG
python -m cdp_batch_mcp benchmark --svg docs/benchmark.svg
```

---

## License

MIT License — Copyright (c) 2026 [Kamer96](https://github.com/Kamer96). See [LICENSE](LICENSE).
