"""Tests for pure-stdlib asyncio RFC 6455 WebSocket client and loopback server."""

from __future__ import annotations

import asyncio
import json

import pytest

from cdp_batch_mcp.ws import (
    OP_CONTINUATION,
    OP_TEXT,
    LoopbackWebSocketServer,
    WebSocketClosedError,
    WebSocketConnection,
    WebSocketHandshakeError,
    compute_accept_key,
    connect,
    encode_frame,
)


def test_rfc6455_accept_key_official_vector() -> None:
    """RFC 6455 Section 1.3 example vector."""
    assert compute_accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_loopback_server_rejects_non_loopback_host() -> None:
    async def dummy(_path: str, _conn: WebSocketConnection) -> None:
        return None

    with pytest.raises(ValueError, match="loopback"):
        LoopbackWebSocketServer(dummy, host="0.0.0.0")


def test_ws_small_16bit_64bit_and_utf8_roundtrip() -> None:
    async def run() -> None:
        async def echo(_path: str, conn: WebSocketConnection) -> None:
            while not conn.closed:
                try:
                    msg = await conn.recv_text(timeout=2.0)
                except WebSocketClosedError:
                    break
                await conn.send_text(msg)

        async with LoopbackWebSocketServer(echo) as srv:
            url = f"ws://{srv.host}:{srv.port}/ws"
            async with await connect(url, timeout=3.0) as client:
                # 7-bit payload (< 126 bytes) with multi-byte UTF-8
                small = "Hello CDP Batch — 日本語 & 🚀"
                await client.send_text(small)
                assert await client.recv_text() == small

                # 16-bit extended payload length (126 <= len <= 65535)
                medium = "M" * 4096
                await client.send_text(medium)
                assert await client.recv_text() == medium

                # 64-bit extended payload length (> 65535)
                large = "L" * 72_000
                await client.send_text(large)
                assert await client.recv_text() == large

    asyncio.run(run())


def test_ws_ping_pong_and_fragmented_frames() -> None:
    async def run() -> None:
        async def handler(_path: str, conn: WebSocketConnection) -> None:
            await conn.ping(b"hb-1")
            # Send a fragmented UTF-8 text message across 3 frames
            parts = [b"chunk-one:", b"chunk-two:", b"done"]
            frames = [
                encode_frame(OP_TEXT, parts[0], masked=False, fin=False),
                encode_frame(OP_CONTINUATION, parts[1], masked=False, fin=False),
                encode_frame(OP_CONTINUATION, parts[2], masked=False, fin=True),
            ]
            for frame in frames:
                conn._writer.write(frame)
            await conn._writer.drain()
            await conn.close(code=1000, reason="finished")

        async with LoopbackWebSocketServer(handler) as srv:
            url = f"ws://{srv.host}:{srv.port}/frag"
            async with await connect(url, timeout=3.0) as client:
                assert await client.recv_text() == "chunk-one:chunk-two:done"
                with pytest.raises(WebSocketClosedError) as exc_info:
                    await client.recv_text()
                assert exc_info.value.code == 1000
                assert exc_info.value.reason == "finished"

    asyncio.run(run())


def test_ws_timeout_and_handshake_errors() -> None:
    async def run() -> None:
        async def silent(_path: str, conn: WebSocketConnection) -> None:
            await asyncio.sleep(0.4)
            await conn.close()

        async with LoopbackWebSocketServer(silent) as srv:
            url = f"ws://{srv.host}:{srv.port}/silent"
            async with await connect(url, timeout=2.0) as client:
                with pytest.raises(TimeoutError):
                    await client.recv_text(timeout=0.05)

        with pytest.raises(WebSocketHandshakeError, match="Unsupported WebSocket scheme"):
            await connect("http://127.0.0.1:9222/devtools")

    asyncio.run(run())


def test_loopback_server_handles_http_and_ws_on_same_port() -> None:
    async def run() -> None:
        async def http_handler(_method: str, path: str) -> tuple[int, str, bytes]:
            if path == "/health":
                return 200, "application/json", json.dumps({"ok": True}).encode("utf-8")
            return 404, "application/json", b'{"ok":false}'

        async def ws_handler(_path: str, conn: WebSocketConnection) -> None:
            msg = await conn.recv_text()
            await conn.send_text(f"ack:{msg}")

        async with LoopbackWebSocketServer(ws_handler, http_handler=http_handler) as srv:
            async with await connect(f"ws://{srv.host}:{srv.port}/live") as client:
                await client.send_text("ping-data")
                assert await client.recv_text() == "ack:ping-data"
            assert srv.ws_connections == 1

    asyncio.run(run())
