"""Additional edge-case, subprocess stdio, and packaging invariant tests."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import cdp_batch_mcp
from cdp_batch_mcp.batch import BatchExecutor
from cdp_batch_mcp.benchmark import MockCDPPage, create_loopback_cdp_server
from cdp_batch_mcp.cdp import CDPError, CDPSession
from cdp_batch_mcp.mcp_server import MCPServer
from cdp_batch_mcp.ws import LoopbackWebSocketServer, WebSocketClosedError, WebSocketConnection

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_subprocess_stdio_mcp_server_clean_stdout(tmp_path: Path) -> None:
    """Spawn ``python -m cdp_batch_mcp serve`` and verify zero stdout pollution."""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    env["CDP_BATCH_STATE_DIR"] = str(tmp_path)

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "cdp_safety_check",
                "arguments": {"url": "https://checkout.stripe.com/pay/cs_test"},
            },
        },
        {"jsonrpc": "2.0", "id": 4, "method": "ping"},
    ]
    stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"

    proc = subprocess.run(
        [sys.executable, "-m", "cdp_batch_mcp", "serve"],
        input=stdin_payload,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 4
    parsed = [json.loads(line) for line in lines]
    assert [msg["id"] for msg in parsed] == [1, 2, 3, 4]
    assert len(parsed[1]["result"]["tools"]) == 7
    safety_payload = json.loads(parsed[2]["result"]["content"][0]["text"])
    assert safety_payload["allowed"] is False


def test_cdp_handles_interleaved_events_and_protocol_errors() -> None:
    async def run() -> None:
        async def ws_handler(_path: str, conn: WebSocketConnection) -> None:
            while not conn.closed:
                try:
                    raw = await conn.recv_text(timeout=3.0)
                except WebSocketClosedError:
                    break
                req = json.loads(raw)
                # Inject an unsolicited CDP event before replying
                await conn.send_text(
                    json.dumps({"method": "Page.loadEventFired", "params": {"timestamp": 1.23}})
                )
                if req["method"] == "Broken.method":
                    await conn.send_text(
                        json.dumps(
                            {
                                "id": req["id"],
                                "error": {"code": -32601, "message": "Method not found"},
                            }
                        )
                    )
                else:
                    await conn.send_text(json.dumps({"id": req["id"], "result": {"ok": True}}))

        async with (
            LoopbackWebSocketServer(ws_handler) as srv,
            CDPSession(ws_url=f"ws://{srv.host}:{srv.port}/cdp") as session,
        ):
            ok_res = await session.send("Runtime.enable")
            assert ok_res == {"ok": True}
            with pytest.raises(CDPError) as exc_info:
                await session.send("Broken.method")
            assert exc_info.value.code == -32601

    asyncio.run(run())


def test_batch_halts_on_post_navigation_human_gate() -> None:
    async def run() -> None:
        page = MockCDPPage()
        executor = BatchExecutor()

        async with (
            create_loopback_cdp_server(page) as srv,
            CDPSession(host=srv.host, port=srv.port) as session,
        ):
            res = await executor.execute_batch(
                session,
                [
                    {"op": "navigate", "url": "https://sandbox.example.test/turnstile-gate"},
                    {"op": "fill", "selector": "#full-name", "value": "Never Reached"},
                ],
            )
            assert res.ok is False
            assert res.status == "human_gate"
            assert res.human_gate_detected is True
            assert res.completed_steps == 0
            assert page.elements["#full-name"].value == ""

    asyncio.run(run())


def test_batch_stop_on_error_false_continues_remaining_steps() -> None:
    async def run() -> None:
        page = MockCDPPage()
        executor = BatchExecutor()

        async with (
            create_loopback_cdp_server(page) as srv,
            CDPSession(host=srv.host, port=srv.port) as session,
        ):
            res = await executor.execute_batch(
                session,
                [
                    {"op": "fill", "selector": "#does-not-exist", "value": "x"},
                    {"op": "fill", "selector": "#full-name", "value": "Recovered"},
                ],
                stop_on_error=False,
            )
            assert res.ok is True
            assert res.completed_steps == 1
            assert res.steps[0]["ok"] is False
            assert res.steps[1]["ok"] is True
            assert page.elements["#full-name"].value == "Recovered"

    asyncio.run(run())


def test_mcp_stdio_returns_parse_error_on_malformed_json(tmp_path: Path) -> None:
    async def run() -> None:
        in_buf = io.BytesIO(b'{not valid json\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        out_buf = io.BytesIO()
        server = MCPServer(state_dir=tmp_path)
        await server.serve_stdio(in_stream=in_buf, out_stream=out_buf)
        lines = [json.loads(line) for line in out_buf.getvalue().decode("utf-8").splitlines()]
        assert lines[0]["error"]["code"] == -32700
        assert lines[1] == {"jsonrpc": "2.0", "id": 2, "result": {}}

    asyncio.run(run())


def test_server_json_manifest_and_zero_dependencies() -> None:
    manifest = json.loads((REPO_ROOT / "server.json").read_text(encoding="utf-8"))
    assert (
        manifest["$schema"]
        == "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
    )
    assert manifest["name"] == "io.github.Kamer96/cdp-batch-mcp"
    assert manifest["version"] == cdp_batch_mcp.__version__
    assert manifest["packages"][0]["registryType"] == "pypi"
    assert manifest["packages"][0]["identifier"] == "cdp-batch-mcp"
    assert manifest["packages"][0]["transport"]["type"] == "stdio"
    env_names = [e["name"] for e in manifest["packages"][0]["environmentVariables"]]
    assert env_names == ["CDP_BATCH_HOST", "CDP_BATCH_PORT", "CDP_BATCH_STATE_DIR"]

    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "dependencies = []" in pyproject
