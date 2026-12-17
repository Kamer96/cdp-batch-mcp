# Changelog

All notable changes to `cdp-batch-mcp` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.1] - 2026-12-17

### Added
- Official MCP Registry (`registry.modelcontextprotocol.io`) PyPI ownership verification marker (`mcp-name: io.github.Kamer96/cdp-batch-mcp`) in `README.md` and `title` metadata in `server.json`.
- Automated Sigstore-verified `mcp-publisher` GitHub Actions OIDC release job (`publish-mcp-registry`) chained after PyPI publishing in `.github/workflows/publish.yml`.

## [0.1.0] - 2026-12-17

### Added
- Pure-stdlib Python 3.10+ asyncio RFC 6455 WebSocket client (`cdp_batch_mcp.ws`) with client masking, 16-bit & 64-bit extended lengths, fragmented frames, ping/pong handling, close handshakes, and a loopback-only HTTP + WebSocket test server.
- Persistent single-socket `CDPSession` (`cdp_batch_mcp.cdp`) with HTTP-only loopback discovery (`/json/version`, `/json/list`), `Target.attachToTarget`, `Runtime.evaluate`, `Page.navigate`, `Input.dispatchMouseEvent`, `Input.insertText`, and `Input.dispatchKeyEvent`.
- Safety-First enforcement layers (`cdp_batch_mcp.safety`): `PrivacyShield`, `HumanGate` (halting cleanly on CAPTCHAs and payment/2FA handoffs without bypassing), and `SubmitGuard` (`allow_submit=False` default).
- Zero-screenshot semantic element finder (`find_elements`) and per-tab Compact Delta Snapshot Engine (`DeltaSnapshotTracker`) with automatic in-browser password redaction (`cdp_batch_mcp.snapshot`).
- Single-socket declarative `BatchExecutor` supporting 14 browser operations with real raw telemetry (`elapsed_ms`, `ms_per_step`, `actions_per_sec`, `round_trips`).
- Parameterized JSON `MacroStore` with safe `{{param}}` substitution and slug validation (`cdp_batch_mcp.macros`).
- Pure-stdlib stdio JSON-RPC 2.0 MCP server (`cdp_batch_mcp.mcp_server`) exposing 7 tools (`cdp_tabs`, `cdp_snapshot`, `cdp_find`, `cdp_batch`, `cdp_macro`, `cdp_safety_check`, `cdp_status`) with NDJSON and Content-Length framing support.
- Reproducible offline loopback benchmark (`cdp-batch-mcp benchmark --svg docs/benchmark.svg`) and CLI (`serve`, `benchmark`, `setup`, `safety-check`, `version`).
- Official MCP Registry `server.json` manifest (`2025-12-11` schema) and cross-platform GitHub Actions CI + PyPI OIDC publish workflows.
