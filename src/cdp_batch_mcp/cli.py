"""Command-line interface for cdp-batch-mcp.

Subcommands:
- ``serve``: Start the stdio JSON-RPC 2.0 MCP server.
- ``benchmark``: Run the reproducible offline local loopback CDP benchmark.
- ``setup <claude-code|codex|cursor>``: Print copy-paste MCP client config.
- ``safety-check <url>``: Run PrivacyShield / HumanGate / SubmitGuard offline.
- ``version``: Print installed version.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from cdp_batch_mcp import __version__
from cdp_batch_mcp.benchmark import run_benchmark, write_benchmark_svg
from cdp_batch_mcp.mcp_server import run_stdio_server
from cdp_batch_mcp.privacy_config import load_privacy_shield_config
from cdp_batch_mcp.safety import SafetyPolicy



def _default_host() -> str:
    return os.environ.get("CDP_BATCH_HOST", "127.0.0.1").strip() or "127.0.0.1"


def _default_port() -> int:
    raw = os.environ.get("CDP_BATCH_PORT", "9222").strip()
    try:
        return int(raw)
    except ValueError:
        return 9222


def build_setup_snippet(
    client: str, *, host: str = "127.0.0.1", port: int = 9222
) -> dict[str, Any]:
    """Build transparent, copy-paste setup instructions for popular MCP clients."""
    norm = client.strip().lower()
    env_block = {
        "CDP_BATCH_HOST": host,
        "CDP_BATCH_PORT": str(port),
    }

    if norm == "claude-code":
        cmd = (
            f"claude mcp add cdp-batch "
            f"-e CDP_BATCH_HOST={host} -e CDP_BATCH_PORT={port} "
            f"-- uvx cdp-batch-mcp serve"
        )
        return {
            "client": "claude-code",
            "command": cmd,
            "mcp_config": {
                "cdp-batch": {
                    "command": "uvx",
                    "args": ["cdp-batch-mcp", "serve"],
                    "env": env_block,
                }
            },
        }

    if norm == "codex":
        cmd = (
            f"codex mcp add cdp-batch "
            f"--env CDP_BATCH_HOST={host} --env CDP_BATCH_PORT={port} "
            f"-- uvx cdp-batch-mcp serve"
        )
        toml_snippet = (
            "[mcp_servers.cdp-batch]\n"
            'command = "uvx"\n'
            'args = ["cdp-batch-mcp", "serve"]\n'
            f'env = {{ CDP_BATCH_HOST = "{host}", CDP_BATCH_PORT = "{port}" }}\n'
        )
        return {
            "client": "codex",
            "command": cmd,
            "toml": toml_snippet,
        }

    if norm == "cursor":
        cursor_json = {
            "mcpServers": {
                "cdp-batch": {
                    "command": "uvx",
                    "args": ["cdp-batch-mcp", "serve"],
                    "env": env_block,
                }
            }
        }
        return {
            "client": "cursor",
            "config_path": ".cursor/mcp.json",
            "mcp_config": cursor_json,
        }

    raise ValueError(f"Unsupported setup client: {client!r}")


def _format_benchmark_table(report: dict[str, Any]) -> str:
    base = report["baseline"]
    batched = report["batched"]
    comp = report["comparison"]
    env = report["environment"]

    def _row(label: str, left: str, right: str) -> str:
        return f"{label:<30} {left:>18} {right:>18}"

    lines = [
        f"cdp-batch-mcp local loopback benchmark ({report['steps']} steps, "
        f"{report['dom_elements']} DOM nodes, median of {report['measured_runs']} runs)",
        f"Environment: Python {env['python']} on {env['system']} (0 runtime dependencies)",
        "",
        _row("Metric", "Step-by-step", "Batched CDP"),
        "-" * 68,
        _row(
            "Wall-clock latency (ms)",
            f"{base['elapsed_ms']:.3f}",
            f"{batched['elapsed_ms']:.3f}",
        ),
        _row(
            "Latency per step (ms/step)",
            f"{base['ms_per_step']:.3f}",
            f"{batched['ms_per_step']:.3f}",
        ),
        _row(
            "Throughput (actions/sec)",
            f"{base['actions_per_sec']:.2f}",
            f"{batched['actions_per_sec']:.2f}",
        ),
        _row("WebSocket handshakes", f"{base['ws_handshakes']:d}", f"{batched['ws_handshakes']:d}"),
        _row("CDP round-trips", f"{base['cdp_round_trips']:d}", f"{batched['cdp_round_trips']:d}"),
        _row("Wire bytes (CDP JSON)", f"{base['wire_bytes']:,d}", f"{batched['wire_bytes']:,d}"),
        _row(
            "Snapshot context (bytes)",
            f"{base['snapshot_payload_bytes']:,d}",
            f"{batched['snapshot_payload_bytes']:,d}",
        ),
        _row("  Delta-only snapshot (bytes)", "n/a", f"{batched['delta_snapshot_bytes']:,d}"),
        _row(
            "Estimated tokens (bytes/4)",
            f"{base['estimated_tokens']:,d}",
            f"{batched['estimated_tokens']:,d}",
        ),
        _row("  Delta-only est. tokens", "n/a", f"{batched['delta_only_tokens']:,d}"),
        "",
        f"Measured speedup: {comp['latency_speedup_x']:.2f}x faster | "
        f"Context payload saved: -{comp['context_payload_reduction_pct']:.1f}% "
        f"(delta-only: -{comp['delta_only_payload_reduction_pct']:.1f}%) | "
        f"WS handshakes: -{comp['handshake_reduction_pct']:.1f}%",
    ]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cdp-batch-mcp",
        description=(
            "Zero-dependency, safety-first Chrome DevTools Protocol (CDP) batching "
            "and compact delta-snapshot MCP server."
        ),
    )
    sub = parser.add_subparsers(dest="command")

    # serve
    p_serve = sub.add_parser("serve", help="Run the stdio JSON-RPC 2.0 MCP server.")
    p_serve.add_argument(
        "--host", default=_default_host(), help="Loopback CDP host (default: 127.0.0.1)"
    )
    p_serve.add_argument(
        "--port", type=int, default=_default_port(), help="CDP port (default: 9222)"
    )
    p_serve.add_argument("--state-dir", default=None, help="Directory for persisted JSON macros")
    p_serve.add_argument("--privacy-config", default=None, help="PrivacyShield JSON config file")
    p_serve.add_argument(
        "--allow-submit",
        action="store_true",
        help="Default SubmitGuard to allow_submit=True (default: False).",
    )

    # benchmark
    p_bench = sub.add_parser(
        "benchmark",
        help="Run the reproducible offline loopback CDP benchmark (<2s).",
    )
    p_bench.add_argument("--steps", type=int, default=25, help="Workflow step count (default: 25)")
    p_bench.add_argument(
        "--runs", type=int, default=3, help="Measured runs for median (default: 3)"
    )
    p_bench.add_argument(
        "--svg", default=None, help="Optional output path for dark-theme SVG chart"
    )
    p_bench.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    # setup
    p_setup = sub.add_parser("setup", help="Print MCP client configuration snippet.")
    p_setup.add_argument(
        "client",
        choices=["claude-code", "codex", "cursor"],
        help="Target MCP client.",
    )
    p_setup.add_argument("--host", default=_default_host(), help="Loopback CDP host")
    p_setup.add_argument("--port", type=int, default=_default_port(), help="CDP port")
    p_setup.add_argument("--json", action="store_true", help="Emit JSON output")

    # safety-check
    p_safety = sub.add_parser(
        "safety-check",
        help="Run PrivacyShield, HumanGate, and SubmitGuard checks offline.",
    )
    p_safety.add_argument("url", help="URL to evaluate.")
    p_safety.add_argument("--title", default="", help="Optional page title")
    p_safety.add_argument("--text", default="", help="Optional page text snippet")
    p_safety.add_argument("--op", default="", help="Optional action op (click, dblclick, key)")
    p_safety.add_argument("--selector", default="", help="Optional target CSS selector")
    p_safety.add_argument("--label", default="", help="Optional button/control text")
    p_safety.add_argument("--element-type", default="", help="Optional HTML input/button type")
    p_safety.add_argument("--allow-submit", action="store_true", help="Approve submit actions")
    p_safety.add_argument("--json", action="store_true", help="Emit JSON output")
    p_safety.add_argument("--privacy-config", default=None, help="PrivacyShield JSON config file")

    # version
    sub.add_parser("version", help="Print cdp-batch-mcp version.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 0

    if args.command == "version":
        sys.stdout.write(f"cdp-batch-mcp {__version__}\n")
        return 0

    if args.command == "serve":
        return run_stdio_server(
            cdp_host=args.host,
            cdp_port=args.port,
            state_dir=args.state_dir,
            default_allow_submit=bool(args.allow_submit),
            policy=(
                SafetyPolicy(privacy_shield=load_privacy_shield_config(args.privacy_config))
                if args.privacy_config
                else None
            ),
        )

    if args.command == "benchmark":
        report = run_benchmark(steps_count=args.steps, runs=args.runs)
        if args.svg:
            svg_file = write_benchmark_svg(report, args.svg)
            report["svg_path"] = str(svg_file)
        if args.json:
            sys.stdout.write(json.dumps(report, indent=2) + "\n")
        else:
            sys.stdout.write(_format_benchmark_table(report) + "\n")
            if args.svg:
                sys.stdout.write(f"\nWrote SVG chart: {args.svg}\n")
        return 0

    if args.command == "setup":
        snippet = build_setup_snippet(args.client, host=args.host, port=args.port)
        if args.json:
            sys.stdout.write(json.dumps(snippet, indent=2) + "\n")
        else:
            if "command" in snippet:
                sys.stdout.write(f"# {snippet['client']} one-liner:\n{snippet['command']}\n")
            if "toml" in snippet:
                sys.stdout.write(f"\n# ~/.codex/config.toml:\n{snippet['toml']}")
            if "mcp_config" in snippet:
                header = snippet.get("config_path", "MCP JSON config")
                sys.stdout.write(f"\n# {header}:\n{json.dumps(snippet['mcp_config'], indent=2)}\n")
        return 0

    if args.command == "safety-check":
        try:
            shield = load_privacy_shield_config(args.privacy_config) if args.privacy_config else None
        except ValueError as exc:
            sys.stderr.write(f"error: {exc}\n")
            return 2
        policy = SafetyPolicy(privacy_shield=shield)
        page_decision = policy.check_page(url=args.url, title=args.title, text=args.text)
        action_decision = None
        if args.op:
            action_decision = policy.submit_guard.check_action(
                args.op,
                selector=args.selector,
                label=args.label,
                element_type=args.element_type,
                allow_submit=bool(args.allow_submit),
            )
        allowed = page_decision.allowed and (
            action_decision.allowed if action_decision is not None else True
        )
        output: dict[str, Any] = {
            "allowed": allowed,
            "human_gate_detected": page_decision.human_gate_detected,
            "page_decision": page_decision.to_dict(),
        }
        if action_decision is not None:
            output["action_decision"] = action_decision.to_dict()

        if args.json:
            sys.stdout.write(json.dumps(output, indent=2) + "\n")
        else:
            verdict = (
                "ALLOWED"
                if allowed
                else ("HUMAN_GATE_HALT" if page_decision.human_gate_detected else "BLOCKED")
            )
            sys.stdout.write(f"{verdict}: {page_decision.reason}\n")
            if action_decision is not None and not action_decision.allowed:
                sys.stdout.write(f"ACTION BLOCKED: {action_decision.reason}\n")
        return 0 if allowed else 2

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
