"""Persistent single-socket Chrome DevTools Protocol (CDP) client.

Uses pure Python 3.10+ stdlib only:
- ``urllib.request`` (HTTP-only opener) for ``/json/version`` and ``/json/list``
- ``cdp_batch_mcp.ws`` for RFC 6455 WebSocket transport
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from cdp_batch_mcp.ws import WebSocketConnection, WebSocketError, connect

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

KEY_DEFINITIONS: dict[str, tuple[str, str, int, str]] = {
    "enter": ("Enter", "Enter", 13, "\r"),
    "return": ("Enter", "Enter", 13, "\r"),
    "tab": ("Tab", "Tab", 9, ""),
    "escape": ("Escape", "Escape", 27, ""),
    "esc": ("Escape", "Escape", 27, ""),
    "backspace": ("Backspace", "Backspace", 8, ""),
    "delete": ("Delete", "Delete", 46, ""),
    "space": (" ", "Space", 32, " "),
    "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
    "home": ("Home", "Home", 36, ""),
    "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""),
    "pagedown": ("PageDown", "PageDown", 34, ""),
}


class CDPError(Exception):
    """Raised when CDP discovery, transport, or a protocol command fails."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        method: str = "",
        data: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.method = method
        self.data = data


@dataclass(frozen=True)
class CDPTarget:
    """Metadata for a Chrome DevTools target returned by ``/json/list``."""

    id: str
    title: str
    url: str
    type: str
    websocket_debugger_url: str

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "title": self.title,
            "url": self.url,
            "type": self.type,
            "websocket_debugger_url": self.websocket_debugger_url,
        }


def _validate_endpoint(host: str, port: int, *, allow_remote: bool = False) -> tuple[str, int]:
    cleaned_host = (host or "").strip()
    if not cleaned_host:
        raise ValueError("CDP host must not be empty")
    if not allow_remote and cleaned_host not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback CDP host {cleaned_host!r} without allow_remote=True"
        )
    if not (1 <= int(port) <= 65535):
        raise ValueError(f"Invalid CDP port: {port}")
    return cleaned_host, int(port)


def _http_get_json(
    host: str,
    port: int,
    path: str,
    *,
    timeout: float = 5.0,
    allow_remote: bool = False,
) -> Any:
    cleaned_host, validated_port = _validate_endpoint(host, port, allow_remote=allow_remote)
    host_part = f"[{cleaned_host}]" if ":" in cleaned_host else cleaned_host
    url = f"http://{host_part}:{validated_port}{path}"
    parsed = urlsplit(url)
    if parsed.scheme != "http":
        raise CDPError(f"Refused non-HTTP discovery URL: {url!r}")

    opener = urllib.request.build_opener(urllib.request.HTTPHandler())
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw)
    except urllib.error.URLError as exc:
        raise CDPError(f"Failed to query CDP endpoint {url}: {exc}") from exc
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise CDPError(f"Invalid CDP discovery response from {url}: {exc}") from exc


def get_browser_version(
    host: str = "127.0.0.1",
    port: int = 9222,
    *,
    timeout: float = 5.0,
    allow_remote: bool = False,
) -> dict[str, Any]:
    """Query ``http://<host>:<port>/json/version`` via stdlib ``urllib.request``."""
    data = _http_get_json(host, port, "/json/version", timeout=timeout, allow_remote=allow_remote)
    if not isinstance(data, dict):
        raise CDPError("Expected JSON object from /json/version")
    return data


def list_targets(
    host: str = "127.0.0.1",
    port: int = 9222,
    *,
    timeout: float = 5.0,
    include_all: bool = False,
    allow_remote: bool = False,
) -> list[CDPTarget]:
    """Query ``http://<host>:<port>/json/list`` and return parsed targets."""
    data = _http_get_json(host, port, "/json/list", timeout=timeout, allow_remote=allow_remote)
    if not isinstance(data, list):
        raise CDPError("Expected JSON array from /json/list")

    targets: list[CDPTarget] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        target_type = str(item.get("type", ""))
        if not include_all and target_type != "page":
            continue
        targets.append(
            CDPTarget(
                id=str(item.get("id", "")),
                title=str(item.get("title", "")),
                url=str(item.get("url", "")),
                type=target_type,
                websocket_debugger_url=str(item.get("webSocketDebuggerUrl", "")),
            )
        )
    return targets


async def async_get_browser_version(
    host: str = "127.0.0.1",
    port: int = 9222,
    *,
    timeout: float = 5.0,
    allow_remote: bool = False,
) -> dict[str, Any]:
    """Non-blocking wrapper around ``get_browser_version``."""
    return await asyncio.to_thread(
        get_browser_version, host, port, timeout=timeout, allow_remote=allow_remote
    )


async def async_list_targets(
    host: str = "127.0.0.1",
    port: int = 9222,
    *,
    timeout: float = 5.0,
    include_all: bool = False,
    allow_remote: bool = False,
) -> list[CDPTarget]:
    """Non-blocking wrapper around ``list_targets``."""
    return await asyncio.to_thread(
        list_targets,
        host,
        port,
        timeout=timeout,
        include_all=include_all,
        allow_remote=allow_remote,
    )


class CDPSession:
    """Persistent single-socket Chrome DevTools Protocol client session."""

    def __init__(
        self,
        *,
        ws_url: str | None = None,
        host: str = "127.0.0.1",
        port: int = 9222,
        target_id: str | None = None,
        timeout: float = 15.0,
        allow_remote: bool = False,
    ) -> None:
        self._explicit_ws_url = ws_url
        self.host = host
        self.port = port
        self.target_id = target_id
        self.timeout = timeout
        self.allow_remote = allow_remote

        self.ws_url: str | None = ws_url
        self.session_id: str | None = None
        self._ws: WebSocketConnection | None = None
        self._recv_task: asyncio.Task[None] | None = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._events: list[dict[str, Any]] = []
        self._max_events = 200

        # Real protocol telemetry counters
        self.round_trips: int = 0
        self.bytes_sent: int = 0
        self.bytes_received: int = 0

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._ws.closed

    async def connect(self) -> None:
        """Resolve a target WebSocket URL if needed and open one persistent socket."""
        if self.connected:
            return

        if not self.ws_url:
            targets = await async_list_targets(
                self.host,
                self.port,
                timeout=min(self.timeout, 5.0),
                allow_remote=self.allow_remote,
            )
            chosen: CDPTarget | None = None
            if self.target_id:
                for target in targets:
                    if target.id == self.target_id:
                        chosen = target
                        break
                if chosen is None:
                    raise CDPError(f"CDP target {self.target_id!r} not found")
            else:
                for target in targets:
                    if target.websocket_debugger_url:
                        chosen = target
                        break
                if chosen is None:
                    version_info = await async_get_browser_version(
                        self.host,
                        self.port,
                        timeout=min(self.timeout, 5.0),
                        allow_remote=self.allow_remote,
                    )
                    browser_ws = str(version_info.get("webSocketDebuggerUrl", ""))
                    if not browser_ws:
                        raise CDPError("No page target or browser webSocketDebuggerUrl available")
                    self.ws_url = browser_ws
            if chosen is not None:
                if not chosen.websocket_debugger_url:
                    raise CDPError(f"Target {chosen.id!r} has no webSocketDebuggerUrl")
                self.target_id = chosen.id
                self.ws_url = chosen.websocket_debugger_url

        if not self.ws_url:
            raise CDPError("No WebSocket URL available for CDP session")

        self._ws = await connect(self.ws_url, timeout=self.timeout)
        self._recv_task = asyncio.create_task(self._recv_loop())

    async def _recv_loop(self) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            while not ws.closed:
                raw_text = await ws.recv_text(timeout=None)
                self.bytes_received += len(raw_text.encode("utf-8"))
                message = json.loads(raw_text)
                if not isinstance(message, dict):
                    continue
                msg_id = message.get("id")
                if isinstance(msg_id, int):
                    future = self._pending.pop(msg_id, None)
                    if future is not None and not future.done():
                        future.set_result(message)
                elif "method" in message:
                    self._events.append(message)
                    if len(self._events) > self._max_events:
                        del self._events[: len(self._events) - self._max_events]
        except asyncio.CancelledError:
            raise
        except (WebSocketError, OSError, json.JSONDecodeError) as exc:
            self._fail_pending(CDPError(f"CDP WebSocket connection closed: {exc}"))

    def _fail_pending(self, exc: Exception) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for future in pending:
            if not future.done():
                future.set_exception(exc)

    async def close(self) -> None:
        """Close the persistent WebSocket and stop the reader task."""
        if self._recv_task is not None:
            self._recv_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._recv_task
            self._recv_task = None
        if self._ws is not None:
            await self._ws.close()
            self._ws = None
        self._fail_pending(CDPError("CDP session closed"))

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a CDP JSON-RPC command over the persistent socket and await its result."""
        if not self.connected:
            await self.connect()
        ws = self._ws
        if ws is None:
            raise CDPError("CDP WebSocket is not connected", method=method)

        self._next_id += 1
        cmd_id = self._next_id
        payload: dict[str, Any] = {"id": cmd_id, "method": method}
        if params:
            payload["params"] = params
        effective_session = session_id if session_id is not None else self.session_id
        if effective_session:
            payload["sessionId"] = effective_session

        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[cmd_id] = future

        encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        self.bytes_sent += len(encoded.encode("utf-8"))

        effective_timeout = self.timeout if timeout is None else timeout
        try:
            await ws.send_text(encoded, timeout=effective_timeout)
            response = await asyncio.wait_for(future, timeout=effective_timeout)
        except asyncio.TimeoutError as exc:
            self._pending.pop(cmd_id, None)
            raise CDPError(
                f"Timed out after {effective_timeout}s waiting for {method}",
                method=method,
            ) from exc
        except Exception:
            self._pending.pop(cmd_id, None)
            raise

        self.round_trips += 1
        if "error" in response and isinstance(response["error"], dict):
            err = response["error"]
            raise CDPError(
                str(err.get("message", f"CDP command {method} failed")),
                code=err.get("code"),
                method=method,
                data=err.get("data"),
            )

        result = response.get("result")
        return result if isinstance(result, dict) else {}

    async def attach_to_target(self, target_id: str, *, flatten: bool = True) -> str:
        """Attach to a CDP target via ``Target.attachToTarget`` and store ``session_id``."""
        res = await self.send(
            "Target.attachToTarget",
            {"targetId": target_id, "flatten": flatten},
            session_id="",
        )
        sid = str(res.get("sessionId", ""))
        if not sid:
            raise CDPError("Target.attachToTarget did not return a sessionId")
        self.target_id = target_id
        self.session_id = sid
        return sid

    async def evaluate(
        self,
        expression: str,
        *,
        await_promise: bool = True,
        return_by_value: bool = True,
        timeout: float | None = None,
    ) -> Any:
        """Evaluate JavaScript via ``Runtime.evaluate`` and unwrap its Python value."""
        res = await self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": await_promise,
                "returnByValue": return_by_value,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in res:
            details = res["exceptionDetails"]
            text = ""
            if isinstance(details, dict):
                exc_obj = details.get("exception")
                if isinstance(exc_obj, dict) and exc_obj.get("description"):
                    text = str(exc_obj["description"])
                else:
                    text = str(details.get("text", "Runtime.evaluate exception"))
            raise CDPError(text or "Runtime.evaluate exception", method="Runtime.evaluate")

        remote_obj = res.get("result")
        if isinstance(remote_obj, dict):
            if "value" in remote_obj:
                return remote_obj["value"]
            if remote_obj.get("type") == "undefined":
                return None
        return None

    async def navigate(self, url: str, *, timeout: float | None = None) -> dict[str, Any]:
        """Navigate the attached page via ``Page.navigate``."""
        res = await self.send("Page.navigate", {"url": url}, timeout=timeout)
        if res.get("errorText"):
            raise CDPError(f"Navigation failed: {res['errorText']}", method="Page.navigate")
        return res

    async def dispatch_mouse_event(
        self,
        event_type: str,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delta_x: float = 0.0,
        delta_y: float = 0.0,
    ) -> dict[str, Any]:
        """Dispatch a CDP ``Input.dispatchMouseEvent``."""
        params: dict[str, Any] = {
            "type": event_type,
            "x": float(x),
            "y": float(y),
        }
        if event_type in ("mousePressed", "mouseReleased"):
            params["button"] = button
            params["clickCount"] = int(click_count)
        if event_type == "mouseWheel":
            params["deltaX"] = float(delta_x)
            params["deltaY"] = float(delta_y)
        return await self.send("Input.dispatchMouseEvent", params)

    async def click_point(self, x: float, y: float, *, click_count: int = 1) -> None:
        """Send mouseMoved -> mousePressed -> mouseReleased at ``(x, y)``."""
        await self.dispatch_mouse_event("mouseMoved", x, y)
        await self.dispatch_mouse_event("mousePressed", x, y, click_count=click_count)
        await self.dispatch_mouse_event("mouseReleased", x, y, click_count=click_count)

    async def insert_text(self, text: str) -> dict[str, Any]:
        """Insert UTF-8 text via ``Input.insertText``."""
        return await self.send("Input.insertText", {"text": text})

    async def dispatch_key_event(
        self,
        event_type: str,
        *,
        key: str = "",
        code: str = "",
        text: str = "",
        windows_virtual_key_code: int = 0,
        modifiers: int = 0,
    ) -> dict[str, Any]:
        """Dispatch a CDP ``Input.dispatchKeyEvent``."""
        params: dict[str, Any] = {"type": event_type}
        if key:
            params["key"] = key
        if code:
            params["code"] = code
        if text:
            params["text"] = text
        if windows_virtual_key_code:
            params["windowsVirtualKeyCode"] = int(windows_virtual_key_code)
            params["nativeVirtualKeyCode"] = int(windows_virtual_key_code)
        if modifiers:
            params["modifiers"] = int(modifiers)
        return await self.send("Input.dispatchKeyEvent", params)

    async def press_key(self, key: str) -> None:
        """Dispatch a complete ``keyDown`` + ``keyUp`` sequence for ``key``."""
        cleaned = (key or "").strip()
        if not cleaned:
            raise ValueError("Key name must not be empty")
        mapped = KEY_DEFINITIONS.get(cleaned.lower())
        if mapped is not None:
            k_name, k_code, vk_code, k_text = mapped
        elif len(cleaned) == 1:
            k_name = cleaned
            k_code = f"Key{cleaned.upper()}" if cleaned.isalpha() else ""
            vk_code = ord(cleaned.upper())
            k_text = cleaned
        else:
            k_name, k_code, vk_code, k_text = cleaned, cleaned, 0, ""

        await self.dispatch_key_event(
            "keyDown",
            key=k_name,
            code=k_code,
            text=k_text,
            windows_virtual_key_code=vk_code,
        )
        await self.dispatch_key_event(
            "keyUp",
            key=k_name,
            code=k_code,
            windows_virtual_key_code=vk_code,
        )

    def reset_telemetry(self) -> None:
        self.round_trips = 0
        self.bytes_sent = 0
        self.bytes_received = 0

    def telemetry_snapshot(self) -> dict[str, int]:
        return {
            "round_trips": self.round_trips,
            "bytes_sent": self.bytes_sent,
            "bytes_received": self.bytes_received,
        }

    async def __aenter__(self) -> CDPSession:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()
