# Good First Issues

Looking to make your first contribution to `cdp-batch-mcp`? Below are 10 well-scoped, high-value issues designed to fit cleanly inside our zero-runtime-dependency, Safety-First architecture.

---

### 1. Support Open Shadow DOM Traversal in `build_snapshot_js`
- **Area**: `src/cdp_batch_mcp/snapshot.py`
- **Scope**: Extend the read-only in-browser interactive element walker to recursively traverse open `el.shadowRoot` trees (behind an opt-in `include_shadow_dom: bool = False` flag) while preserving compact deterministic keys and password redaction.
- **Acceptance**: Unit tests with mock snapshot payloads and a clear `max_elements` guard.

### 2. Add `cdp-batch-mcp doctor` Subcommand for Local Chrome Diagnostics
- **Area**: `src/cdp_batch_mcp/cli.py`
- **Scope**: Add a read-only `doctor` command that checks Python version, `CDP_BATCH_HOST`/`CDP_BATCH_PORT` reachability (`/json/version`), open tab count, `CDP_BATCH_STATE_DIR` writability, and prints actionable troubleshooting hints when Chrome is not launched with `--remote-debugging-port`.
- **Acceptance**: Works cleanly both when a mock loopback server is up and when no port is listening.

### 3. Per-Tab Delta Baseline Diff Summary Counts
- **Area**: `src/cdp_batch_mcp/snapshot.py`
- **Scope**: Add a compact `summary` block (`{"added": N, "changed": M, "removed": K}`) to `DeltaSnapshot.to_dict()` when `is_delta=True` so agents can glance at change counts before scanning field diffs.
- **Acceptance**: Backwards-compatible `to_dict()` schema + unit tests in `tests/test_snapshot.py`.

### 4. Configurable `PrivacyShield` Allow/Deny Rules via JSON Config File
- **Area**: `src/cdp_batch_mcp/safety.py`, `src/cdp_batch_mcp/cli.py`
- **Scope**: Support loading optional user allowlist/denylist rules from `<CDP_BATCH_STATE_DIR>/policy.json` (never weakening `HumanGate` CAPTCHA detection), exposed via `--policy-file` on `serve` and `safety-check`.
- **Acceptance**: Strict schema validation + unit tests confirming `HumanGate` remains non-bypassable.

### 5. Add `wait_navigation` / URL Pattern Condition to `assert` & `wait_selector`
- **Area**: `src/cdp_batch_mcp/batch.py`
- **Scope**: Add optional `state="hidden"` / `state="detached"` waiting support to `wait_selector` so batches can reliably wait for loading spinners to disappear before extracting results.
- **Acceptance**: Works in both real V8 JS snippet and `MockCDPPage` + end-to-end test in `tests/test_cdp_and_batch.py`.

### 6. Keyboard Modifier Combos (`Control+a`, `Shift+Tab`, `Meta+c`) in `CDPSession.press_key`
- **Area**: `src/cdp_batch_mcp/cdp.py`
- **Scope**: Parse modifier prefixes (`Alt+`, `Control+`, `Meta+`, `Shift+`) into the CDP `Input.dispatchKeyEvent` bitmask (`Alt=1, Ctrl=2, Meta=4, Shift=8`) while preserving existing single-key behavior.
- **Acceptance**: Table-driven pytest coverage of single keys and modifier combinations.

### 7. Export & Import Macro Bundles (`cdp-batch-mcp macro export|import`)
- **Area**: `src/cdp_batch_mcp/macros.py`, `src/cdp_batch_mcp/cli.py`
- **Scope**: Add CLI helpers to export saved macros to a single portable JSON bundle and import bundles with strict slug/op validation and `--overwrite` opt-in.
- **Acceptance**: Round-trip test verifying path-traversal rejection and unsupported-op rejection on import.

### 8. Optional Structured Audit Log (`CDP_BATCH_AUDIT_LOG`) for Safety Decisions
- **Area**: `src/cdp_batch_mcp/batch.py`, `src/cdp_batch_mcp/mcp_server.py`
- **Scope**: When `CDP_BATCH_AUDIT_LOG=/path/to/audit.jsonl` is set, append sanitized JSONL entries recording timestamp, tool/op name, host-only URL (query strings stripped), and safety decision (`ok`, `privacy_blocked`, `human_gate_detected`, `submit_blocked`)—never logging form values or secrets.
- **Acceptance**: Unit tests asserting query parameters and `fill` values are never written to the audit file.

### 9. Multi-Tab Benchmark Scenario in `benchmark.py`
- **Area**: `src/cdp_batch_mcp/benchmark.py`
- **Scope**: Add an optional `--scenario multi-tab` mode to `benchmark` that switches between 3 tabs with independent `DeltaSnapshotTracker` baselines to demonstrate per-tab delta efficiency under realistic workspace multitasking.
- **Acceptance**: Runs offline in `<2s` with real measured metrics and passes `pytest`.

### 10. VS Code / Windsurf Setup Snippets in `cdp-batch-mcp setup`
- **Area**: `src/cdp_batch_mcp/cli.py`, `README.md`
- **Scope**: Extend `cdp-batch-mcp setup` with `vscode` (`.vscode/mcp.json`) and `windsurf` configuration snippets alongside `claude-code`, `codex`, and `cursor`.
- **Acceptance**: CLI JSON & human-readable output tests in `tests/test_mcp_and_cli.py`.
