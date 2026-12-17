"""Pure-stdlib asyncio RFC 6455 WebSocket client and loopback test server.

Designed for Chrome DevTools Protocol (CDP) sessions with zero external runtime
dependencies. Supports client masking, 16-bit and 64-bit extended payload
lengths, fragmented text frames, ping/pong keepalives, close handshakes, and
per-operation timeouts.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import os
import ssl
import struct
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONTINUATION = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA

DEFAULT_MAX_MESSAGE_BYTES = 16 * 1024 * 1024  # 16 MiB
MAX_HEADER_BYTES = 64 * 1024


class WebSocketError(Exception):
    """Base error raised for WebSocket protocol or transport failures."""


class WebSocketHandshakeError(WebSocketError):
    """Raised when the HTTP/1.1 WebSocket upgrade handshake fails."""


class WebSocketClosedError(WebSocketError):
    """Raised when reading from or writing to a closed WebSocket connection."""

    def __init__(
        self,
        message: str = "WebSocket connection closed",
        *,
        code: int | None = None,
        reason: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.reason = reason


def compute_accept_key(sec_websocket_key: str) -> str:
    """Compute the RFC 6455 Sec-WebSocket-Accept header value."""
    digest = hashlib.sha1(
        (sec_websocket_key.strip() + WS_GUID).encode("ascii"),
        usedforsecurity=False,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def _apply_mask(data: bytes, mask_key: bytes) -> bytes:
    """XOR-mask or unmask WebSocket payload bytes using a 4-byte key."""
    if not data:
        return b""
    length = len(data)
    repeated = (mask_key * ((length // 4) + 1))[:length]
    masked = int.from_bytes(data, "big") ^ int.from_bytes(repeated, "big")
    return masked.to_bytes(length, "big")


def encode_frame(
    opcode: int,
    payload: bytes = b"",
    *,
    masked: bool,
    fin: bool = True,
) -> bytes:
    """Encode a single RFC 6455 frame."""
    header = bytearray()
    header.append((0x80 if fin else 0x00) | (opcode & 0x0F))

    length = len(payload)
    mask_bit = 0x80 if masked else 0x00
    if length < 126:
        header.append(mask_bit | length)
    elif length <= 0xFFFF:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))

    if masked:
        mask_key = os.urandom(4)
        header.extend(mask_key)
        header.extend(_apply_mask(payload, mask_key))
    else:
        header.extend(payload)

    return bytes(header)


async def _read_exact(
    reader: asyncio.StreamReader,
    count: int,
    timeout: float | None,
) -> bytes:
    try:
        coro = reader.readexactly(count)
        return await (asyncio.wait_for(coro, timeout) if timeout is not None else coro)
    except asyncio.IncompleteReadError as exc:
        raise WebSocketClosedError("Unexpected EOF while reading WebSocket frame") from exc
    except asyncio.TimeoutError as exc:
        raise TimeoutError(f"Timed out waiting for {count} WebSocket bytes") from exc


async def _read_frame(
    reader: asyncio.StreamReader,
    *,
    max_message_bytes: int,
    timeout: float | None,
) -> tuple[bool, int, bytes, bool]:
    first_two = await _read_exact(reader, 2, timeout)
    b0, b1 = first_two[0], first_two[1]
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    is_masked = bool(b1 & 0x80)
    length_code = b1 & 0x7F

    if length_code == 126:
        payload_len = struct.unpack("!H", await _read_exact(reader, 2, timeout))[0]
    elif length_code == 127:
        payload_len = struct.unpack("!Q", await _read_exact(reader, 8, timeout))[0]
    else:
        payload_len = length_code

    if payload_len > max_message_bytes:
        raise WebSocketError(
            f"WebSocket frame payload ({payload_len} bytes) exceeds limit ({max_message_bytes})"
        )

    mask_key = await _read_exact(reader, 4, timeout) if is_masked else b""
    payload = await _read_exact(reader, payload_len, timeout) if payload_len else b""
    if is_masked:
        payload = _apply_mask(payload, mask_key)

    return fin, opcode, payload, is_masked


class WebSocketConnection:
    """Asyncio RFC 6455 WebSocket connection (client or server endpoint)."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        is_client: bool,
        default_timeout: float | None = 30.0,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._is_client = is_client
        self._default_timeout = default_timeout
        self._max_message_bytes = max_message_bytes
        self._write_lock = asyncio.Lock()
        self._closed = False
        self._close_sent = False
        self.bytes_sent = 0
        self.bytes_received = 0

    @property
    def closed(self) -> bool:
        return self._closed

    async def _send_frame(
        self,
        opcode: int,
        payload: bytes,
        *,
        timeout: float | None = None,
    ) -> None:
        if self._closed:
            raise WebSocketClosedError("Cannot send on a closed WebSocket connection")
        frame = encode_frame(opcode, payload, masked=self._is_client, fin=True)
        effective_timeout = self._default_timeout if timeout is None else timeout
        async with self._write_lock:
            self._writer.write(frame)
            self.bytes_sent += len(frame)
            drain_coro = self._writer.drain()
            if effective_timeout is not None:
                await asyncio.wait_for(drain_coro, effective_timeout)
            else:
                await drain_coro

    async def send_text(self, text: str, *, timeout: float | None = None) -> None:
        """Send a UTF-8 text message."""
        await self._send_frame(OP_TEXT, text.encode("utf-8"), timeout=timeout)

    async def send_bytes(self, data: bytes, *, timeout: float | None = None) -> None:
        """Send a binary message."""
        await self._send_frame(OP_BINARY, data, timeout=timeout)

    async def ping(self, payload: bytes = b"", *, timeout: float | None = None) -> None:
        """Send an RFC 6455 Ping control frame."""
        if len(payload) > 125:
            raise ValueError("Ping payload must be <= 125 bytes")
        await self._send_frame(OP_PING, payload, timeout=timeout)

    async def pong(self, payload: bytes = b"", *, timeout: float | None = None) -> None:
        """Send an RFC 6455 Pong control frame."""
        if len(payload) > 125:
            raise ValueError("Pong payload must be <= 125 bytes")
        await self._send_frame(OP_PONG, payload, timeout=timeout)

    async def recv_text(self, *, timeout: float | None = None) -> str:
        """Receive the next complete UTF-8 text message, handling control frames."""
        if self._closed:
            raise WebSocketClosedError("WebSocket connection is already closed")

        effective_timeout = self._default_timeout if timeout is None else timeout
        fragments: list[bytes] = []
        total_len = 0
        collecting = False

        while True:
            fin, opcode, payload, _is_masked = await _read_frame(
                self._reader,
                max_message_bytes=self._max_message_bytes,
                timeout=effective_timeout,
            )
            self.bytes_received += len(payload)

            if opcode == OP_PING:
                if not self._closed:
                    await self.pong(payload[:125], timeout=effective_timeout)
                continue

            if opcode == OP_PONG:
                continue

            if opcode == OP_CLOSE:
                code: int | None = None
                reason = ""
                if len(payload) >= 2:
                    code = struct.unpack("!H", payload[:2])[0]
                    reason = payload[2:].decode("utf-8", errors="replace")
                if not self._close_sent and not self._closed:
                    reply_payload = struct.pack("!H", code or 1000)
                    with contextlib.suppress(OSError, WebSocketError, TimeoutError):
                        await self._send_frame(OP_CLOSE, reply_payload, timeout=1.0)
                    self._close_sent = True
                await self._close_transport()
                raise WebSocketClosedError(
                    f"WebSocket closed by peer (code={code}, reason={reason!r})",
                    code=code,
                    reason=reason,
                )

            if opcode == OP_TEXT:
                if collecting:
                    raise WebSocketError("Received new TEXT frame before continuation finished")
                total_len += len(payload)
                if total_len > self._max_message_bytes:
                    raise WebSocketError("Assembled text message exceeds max_message_bytes")
                if fin:
                    return payload.decode("utf-8")
                fragments.append(payload)
                collecting = True
                continue

            if opcode == OP_CONTINUATION:
                if not collecting:
                    raise WebSocketError("Received unexpected CONTINUATION frame")
                total_len += len(payload)
                if total_len > self._max_message_bytes:
                    raise WebSocketError("Assembled text message exceeds max_message_bytes")
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8")
                continue

            if opcode == OP_BINARY:
                raise WebSocketError("Unexpected binary frame while waiting for text")

            raise WebSocketError(f"Unsupported WebSocket opcode: 0x{opcode:x}")

    async def _close_transport(self) -> None:
        self._closed = True
        if not self._writer.is_closing():
            self._writer.close()
        with contextlib.suppress(OSError, TimeoutError):
            await asyncio.wait_for(self._writer.wait_closed(), timeout=1.0)

    async def close(
        self,
        code: int = 1000,
        reason: str = "",
        *,
        timeout: float | None = 2.0,
    ) -> None:
        """Gracefully send a Close frame and close the underlying TCP stream."""
        if self._closed:
            return
        if not self._close_sent:
            reason_bytes = reason.encode("utf-8")[:123]
            payload = struct.pack("!H", code) + reason_bytes
            with contextlib.suppress(OSError, WebSocketError, TimeoutError):
                await self._send_frame(OP_CLOSE, payload, timeout=timeout)
            self._close_sent = True
        await self._close_transport()

    async def __aenter__(self) -> WebSocketConnection:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()


async def _read_http_head(reader: asyncio.StreamReader, timeout: float | None) -> bytes:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        coro = reader.read(4096)
        chunk = await (asyncio.wait_for(coro, timeout) if timeout is not None else coro)
        if not chunk:
            raise WebSocketHandshakeError("Connection closed during HTTP handshake")
        buf.extend(chunk)
        if len(buf) > MAX_HEADER_BYTES:
            raise WebSocketHandshakeError("HTTP handshake headers exceed maximum allowed size")
    return bytes(buf)


async def connect(
    url: str,
    *,
    timeout: float = 10.0,
    max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
    extra_headers: dict[str, str] | None = None,
) -> WebSocketConnection:
    """Open a pure-stdlib asyncio RFC 6455 WebSocket client connection."""
    parsed = urlsplit(url)
    if parsed.scheme not in ("ws", "wss"):
        raise WebSocketHandshakeError(f"Unsupported WebSocket scheme: {parsed.scheme!r}")
    if not parsed.hostname:
        raise WebSocketHandshakeError(f"Missing hostname in WebSocket URL: {url!r}")

    use_ssl = parsed.scheme == "wss"
    port = parsed.port or (443 if use_ssl else 80)
    host = parsed.hostname
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"

    ssl_ctx = ssl.create_default_context() if use_ssl else None
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=ssl_ctx),
            timeout=timeout,
        )
    except asyncio.TimeoutError as exc:
        raise TimeoutError(f"Timed out connecting to {url}") from exc
    except OSError as exc:
        raise WebSocketHandshakeError(f"Failed to connect to {url}: {exc}") from exc

    key = base64.b64encode(os.urandom(16)).decode("ascii")
    host_header = f"{host}:{port}" if parsed.port else host
    header_lines = [
        f"GET {target} HTTP/1.1",
        f"Host: {host_header}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    if extra_headers:
        for name, value in extra_headers.items():
            header_lines.append(f"{name}: {value}")
    request_bytes = ("\r\n".join(header_lines) + "\r\n\r\n").encode("ascii")

    try:
        writer.write(request_bytes)
        await asyncio.wait_for(writer.drain(), timeout=timeout)

        raw_response = await _read_http_head(reader, timeout=timeout)
        head, remainder = raw_response.split(b"\r\n\r\n", 1)
        if remainder:
            reader.feed_data(remainder)

        lines = head.decode("iso-8859-1").split("\r\n")
        if not lines or " 101 " not in f"{lines[0]} ":
            status_line = lines[0] if lines else "<empty>"
            raise WebSocketHandshakeError(
                f"Expected HTTP 101 Switching Protocols, got {status_line}"
            )

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        expected_accept = compute_accept_key(key)
        actual_accept = headers.get("sec-websocket-accept", "")
        if actual_accept != expected_accept:
            raise WebSocketHandshakeError(
                f"Invalid Sec-WebSocket-Accept: expected {expected_accept!r}, got {actual_accept!r}"
            )
    except Exception:
        writer.close()
        with contextlib.suppress(OSError, TimeoutError):
            await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
        raise

    return WebSocketConnection(
        reader,
        writer,
        is_client=True,
        default_timeout=timeout,
        max_message_bytes=max_message_bytes,
    )


HttpHandler = Callable[[str, str], Awaitable[tuple[int, str, bytes]]]
WsHandler = Callable[[str, WebSocketConnection], Awaitable[None]]


class LoopbackWebSocketServer:
    """Lightweight loopback-only HTTP + RFC 6455 WebSocket server for tests and benchmarks."""

    def __init__(
        self,
        ws_handler: WsHandler,
        *,
        http_handler: HttpHandler | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("LoopbackWebSocketServer only binds to loopback addresses")
        self._ws_handler = ws_handler
        self._http_handler = http_handler
        self._host = host
        self._requested_port = port
        self._server: asyncio.AbstractServer | None = None
        self._active_tasks: set[asyncio.Task[None]] = set()
        self.port: int = port
        self.ws_connections: int = 0
        self.http_requests: int = 0

    @property
    def host(self) -> str:
        return self._host

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_client,
            host=self._host,
            port=self._requested_port,
        )
        sockets = self._server.sockets
        if not sockets:
            raise RuntimeError("LoopbackWebSocketServer failed to bind a socket")
        self.port = int(sockets[0].getsockname()[1])

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        tasks = list(self._active_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._active_tasks.clear()

    def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.create_task(self._dispatch_client(reader, writer))
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)

    async def _dispatch_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            raw = await _read_http_head(reader, timeout=5.0)
            head, remainder = raw.split(b"\r\n\r\n", 1)
            if remainder:
                reader.feed_data(remainder)

            lines = head.decode("iso-8859-1").split("\r\n")
            if not lines:
                return
            parts = lines[0].split(" ")
            if len(parts) < 2:
                return
            method, path = parts[0], parts[1]

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if headers.get("upgrade", "").lower() == "websocket":
                key = headers.get("sec-websocket-key", "")
                if not key:
                    writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
                    return
                accept = compute_accept_key(key)
                response = (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n"
                    "\r\n"
                ).encode("ascii")
                writer.write(response)
                await writer.drain()
                self.ws_connections += 1
                conn = WebSocketConnection(reader, writer, is_client=False, default_timeout=10.0)
                try:
                    await self._ws_handler(path, conn)
                finally:
                    await conn.close()
                return

            self.http_requests += 1
            if self._http_handler is None:
                body = b'{"error":"not_found"}'
                status_code = 404
                content_type = "application/json"
            else:
                status_code, content_type, body = await self._http_handler(method, path)

            reason_phrase = {200: "OK", 400: "Bad Request", 404: "Not Found"}.get(status_code, "OK")
            http_resp = (
                f"HTTP/1.1 {status_code} {reason_phrase}\r\n"
                f"Content-Type: {content_type}\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode("ascii") + body
            writer.write(http_resp)
            await writer.drain()
        except (asyncio.CancelledError, OSError, WebSocketError, TimeoutError):
            pass
        finally:
            if not writer.is_closing():
                writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)

    async def __aenter__(self) -> LoopbackWebSocketServer:
        await self.start()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.stop()
