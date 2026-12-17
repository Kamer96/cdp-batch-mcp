"""Tests for the pure-stdlib stdio JSON-RPC 2.0 MCP server, CLI, and benchmark."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

import pytest

from cdp_batch_mcp.benchmark import MockCDPPage, create_loopback_cdp_server
from cdp_batch_mcp.cli import main as cli_main
from cdp_batch_mcp.mcp_server import MCPServer, read_stdio_message, write_stdio_message

EXPECTED_TOOLS = {
    "cdp_tabs",
    "cdp_snapshot",
    "cdp_find",
    "cdp_batch",
    "cdp_macro",
    "cdp_safety_check",
    "cdp_status",
}


def test_mcp_protocol_lifecycle_and_all_7_tools(tmp_path: Path) -> None:
    async def run() -> None:
        page = MockCDPPage()
        async with create_loopback_cdp_server(page) as srv:
            server = MCPServer(cdp_host=srv.host, cdp_port=srv.port, state_dir=tmp_path)
            try:
                # initialize
                init_resp = await server.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "2025-03-26"},
                    }
                )
                assert init_resp is not None
                assert init_resp["result"]["protocolVersion"] == "2025-03-26"
                assert init_resp["result"]["serverInfo"]["name"] == "cdp-batch-mcp"

                # notifications/initialized emits no response
                notif_resp = await server.handle_message(
                    {"jsonrpc": "2.0", "method": "notifications/initialized"}
                )
                assert notif_resp is None

                # ping
                ping_resp = await server.handle_message(
                    {"jsonrpc": "2.0", "id": 2, "method": "ping"}
                )
                assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

                # tools/list
                list_resp = await server.handle_message(
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}
                )
                assert list_resp is not None
                tool_names = {t["name"] for t in list_resp["result"]["tools"]}
                assert tool_names == EXPECTED_TOOLS

                # Helper for calling tools
                async def call_tool(
                    req_id: int, name: str, args: dict[str, object]
                ) -> dict[str, object]:
                    resp = await server.handle_message(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "method": "tools/call",
                            "params": {"name": name, "arguments": args},
                        }
                    )
                    assert resp is not None
                    body = resp["result"]
                    return {
                        "isError": body["isError"],
                        "data": json.loads(body["content"][0]["text"]),
                    }

                # 1. cdp_status
                status_res = await call_tool(4, "cdp_status", {"probe_browser": True})
                assert status_res["isError"] is False
                assert status_res["data"]["cdp"]["reachable"] is True
                assert status_res["data"]["server"]["name"] == "cdp-batch-mcp"

                # 2. cdp_tabs
                tabs_res = await call_tool(5, "cdp_tabs", {})
                assert tabs_res["isError"] is False
                assert tabs_res["data"]["count"] == 1
                assert tabs_res["data"]["tabs"][0]["safety_allowed"] is True

                # 3. cdp_snapshot (baseline then delta)
                snap1 = await call_tool(6, "cdp_snapshot", {"only_changed": False})
                assert snap1["data"]["snapshot"]["is_delta"] is False
                assert snap1["data"]["snapshot"]["total_elements"] == 40

                # 4. cdp_find
                find_res = await call_tool(
                    7, "cdp_find", {"query": "Work email", "refresh": False}
                )
                assert find_res["isError"] is False
                assert find_res["data"]["matches"][0]["selector"] == "#work-email"

                # 5. cdp_batch with delta
                batch_res = await call_tool(
                    8,
                    "cdp_batch",
                    {
                        "steps": [
                            {"op": "fill", "selector": "#full-name", "value": "Margaret Hamilton"},
                            {"op": "click", "selector": "#btn-preview"},
                            {"op": "extract", "selector": "#preview-summary", "save_as": "out"},
                        ],
                        "include_delta": True,
                    },
                )
                assert batch_res["isError"] is False
                assert batch_res["data"]["extracted"]["out"].startswith("Margaret Hamilton")
                delta = batch_res["data"]["delta_snapshot"]
                assert delta["is_delta"] is True
                assert delta["changed"]
                assert delta["summary"] == {
                    "added": len(delta["added"]),
                    "changed": len(delta["changed"]),
                    "removed": len(delta["removed"]),
                }

                # 6. cdp_macro (save -> list -> render -> run -> delete)
                save_res = await call_tool(
                    9,
                    "cdp_macro",
                    {
                        "action": "save",
                        "name": "set-city",
                        "steps": [{"op": "fill", "selector": "#city-input", "value": "{{city}}"}],
                    },
                )
                assert save_res["isError"] is False

                run_res = await call_tool(
                    10,
                    "cdp_macro",
                    {"action": "run", "name": "set-city", "params": {"city": "Cambridge"}},
                )
                assert run_res["isError"] is False
                assert page.elements["#city-input"].value == "Cambridge"

                del_res = await call_tool(
                    11, "cdp_macro", {"action": "delete", "name": "set-city"}
                )
                assert del_res["data"]["deleted"] is True

                # 7. cdp_safety_check (offline)
                safety_res = await call_tool(
                    12,
                    "cdp_safety_check",
                    {
                        "url": "https://sandbox.example.test/checkout",
                        "text": "Please verify you are human",
                    },
                )
                assert safety_res["isError"] is False
                assert safety_res["data"]["allowed"] is False
                assert safety_res["data"]["human_gate_detected"] is True

                # Unknown method -> -32601
                unknown = await server.handle_message(
                    {"jsonrpc": "2.0", "id": 99, "method": "nonexistent/method"}
                )
                assert unknown is not None
                assert unknown["error"]["code"] == -32601
            finally:
                await server.close()

    asyncio.run(run())


def test_stdio_ndjson_and_content_length_framing(tmp_path: Path) -> None:
    async def run() -> None:
        # NDJSON round-trip over binary streams (zero extra stdout noise)
        in_buf = io.BytesIO(
            b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
            b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
        )
        out_buf = io.BytesIO()
        server = MCPServer(state_dir=tmp_path)
        await server.serve_stdio(in_stream=in_buf, out_stream=out_buf)

        raw_lines = out_buf.getvalue().decode("utf-8").splitlines()
        assert len(raw_lines) == 1
        assert json.loads(raw_lines[0]) == {"jsonrpc": "2.0", "id": 1, "result": {}}

        # Content-Length framing round-trip
        cl_in = io.BytesIO()
        write_stdio_message(
            cl_in,
            {"jsonrpc": "2.0", "id": 7, "method": "ping"},
            use_content_length=True,
        )
        cl_in.seek(0)
        cl_out = io.BytesIO()
        server2 = MCPServer(state_dir=tmp_path)
        await server2.serve_stdio(in_stream=cl_in, out_stream=cl_out)
        cl_out.seek(0)
        decoded = read_stdio_message(cl_out)
        assert decoded is not None
        msg, used_cl = decoded
        assert used_cl is True
        assert msg == {"jsonrpc": "2.0", "id": 7, "result": {}}

    asyncio.run(run())


def test_cli_version_setup_safety_check_and_benchmark(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cdp_batch_mcp import __version__

    assert cli_main(["version"]) == 0
    ver_out = capsys.readouterr().out
    assert "cdp-batch-mcp" in ver_out
    assert __version__ in ver_out

    monkeypatch.setenv("CDP_BATCH_HOST", "127.0.0.1")
    monkeypatch.setenv("CDP_BATCH_PORT", "9333")
    for client in ("claude-code", "codex", "cursor"):
        assert cli_main(["setup", client, "--json"]) == 0
        parsed = json.loads(capsys.readouterr().out)
        assert parsed["client"] == client
        serialized = json.dumps(parsed)
        assert "CDP_BATCH_HOST" in serialized
        assert "CDP_BATCH_PORT" in serialized
        assert "9333" in serialized
        assert "cdp-batch-mcp" in serialized

    # Safe URL exits 0
    assert cli_main(["safety-check", "https://docs.python.org/3/", "--json"]) == 0
    safe_out = json.loads(capsys.readouterr().out)
    assert safe_out["allowed"] is True

    # Password manager URL exits 2
    assert cli_main(["safety-check", "https://my.1password.com/home", "--json"]) == 2
    blocked_out = json.loads(capsys.readouterr().out)
    assert blocked_out["allowed"] is False

    # CAPTCHA page exits 2 with human_gate_detected=True
    assert (
        cli_main(
            [
                "safety-check",
                "https://example.test/login",
                "--text",
                "Please verify you are human",
                "--json",
            ]
        )
        == 2
    )
    gate_out = json.loads(capsys.readouterr().out)
    assert gate_out["human_gate_detected"] is True

    # Offline reproducible benchmark + SVG generation
    svg_out = tmp_path / "bench.svg"
    assert (
        cli_main(["benchmark", "--steps", "25", "--runs", "2", "--svg", str(svg_out), "--json"])
        == 0
    )
    bench = json.loads(capsys.readouterr().out)
    assert bench["benchmark"] == "cdp-batch-mcp-loopback"
    assert bench["steps"] == 25
    assert bench["baseline"]["ws_handshakes"] == 25
    assert bench["batched"]["ws_handshakes"] == 1
    assert bench["batched"]["snapshot_payload_bytes"] < bench["baseline"]["snapshot_payload_bytes"]
    assert svg_out.is_file()
    svg_text = svg_out.read_text(encoding="utf-8")
    assert "<svg" in svg_text
    assert "cdp-batch-mcp — Reproducible Local Loopback Benchmark" in svg_text
    assert "#101c2e" in svg_text
    assert "#4bdfc0" in svg_text
    assert "#ffa571" in svg_text
