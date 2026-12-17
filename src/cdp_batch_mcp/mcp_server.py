"""Pure-stdlib stdio JSON-RPC 2.0 MCP server for cdp-batch-mcp.

Exposes 7 focused browser-automation tools over newline-delimited JSON-RPC 2.0
(also compatible with Content-Length framing). Never writes diagnostic text to
stdout; all logs go exclusively to stderr.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys
from pathlib import Path
from typing import Any, BinaryIO

from cdp_batch_mcp.batch import SUPPORTED_OPS, BatchExecutor
from cdp_batch_mcp.cdp import (
    CDPError,
    CDPSession,
    async_get_browser_version,
    async_list_targets,
)
from cdp_batch_mcp.macros import MacroStore
from cdp_batch_mcp.safety import SafetyPolicy
from cdp_batch_mcp.snapshot import DeltaSnapshotTracker, capture_snapshot, find_elements

__all__ = ["MCPServer", "TOOL_DEFINITIONS", "run_stdio_server"]

logger = logging.getLogger("cdp_batch_mcp.mcp")

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

SERVER_VERSION = "0.1.0"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "cdp_tabs",
        "description": (
            "List open Chrome DevTools Protocol (CDP) tabs with PrivacyShield safety "
            "annotations so the agent can select a safe target tab."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_all": {
                    "type": "boolean",
                    "description": "Include non-page targets (service workers, extensions).",
                    "default": False,
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "cdp_snapshot",
        "description": (
            "Capture a zero-screenshot semantic DOM snapshot of interactive elements, "
            "or a compact per-tab delta diff (added/changed/removed) when only_changed=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tab_id": {
                    "type": "string",
                    "description": "Optional CDP target ID (defaults to the first page tab).",
                },
                "only_changed": {
                    "type": "boolean",
                    "description": (
                        "Return only added/changed/removed nodes since the last snapshot."
                    ),
                    "default": False,
                },
                "max_elements": {
                    "type": "integer",
                    "description": "Maximum interactive elements to extract (1-1000).",
                    "default": 200,
                    "minimum": 1,
                    "maximum": 1000,
                },
                "reset_baseline": {
                    "type": "boolean",
                    "description": "Clear cached baseline for tab_id before capturing.",
                    "default": False,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "cdp_find",
        "description": (
            "Zero-screenshot semantic element finder. Ranks interactive DOM controls "
            "by query, ARIA role, HTML tag, text, or CSS selector."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Free-text semantic search query."},
                "role": {"type": "string", "description": "Filter by ARIA role (button, textbox)."},
                "tag": {"type": "string", "description": "Filter by HTML tag (input, a, button)."},
                "text": {"type": "string", "description": "Filter by visible text substring."},
                "selector": {"type": "string", "description": "Filter by CSS selector substring."},
                "visible_only": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
                "tab_id": {"type": "string", "description": "Optional CDP target ID."},
                "refresh": {
                    "type": "boolean",
                    "description": "Capture a fresh DOM snapshot before searching.",
                    "default": True,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "cdp_batch",
        "description": (
            "Execute a declarative batch of up to 14 browser ops (navigate, wait_selector, "
            "click, dblclick, fill, type, key, check, uncheck, select_option, scroll, "
            "extract, assert, sleep) over a single persistent CDP WebSocket with "
            "PrivacyShield, HumanGate, and SubmitGuard enforcement."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "description": "Ordered list of declarative step objects with 'op'.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {
                                "type": "string",
                                "enum": sorted(SUPPORTED_OPS),
                            }
                        },
                        "required": ["op"],
                    },
                    "minItems": 1,
                },
                "tab_id": {"type": "string", "description": "Optional CDP target ID."},
                "allow_submit": {
                    "type": "boolean",
                    "description": "Explicitly allow submit/checkout/delete button clicks.",
                    "default": False,
                },
                "stop_on_error": {"type": "boolean", "default": True},
                "include_delta": {
                    "type": "boolean",
                    "description": "Append a compact delta snapshot after the batch completes.",
                    "default": False,
                },
            },
            "required": ["steps"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cdp_macro",
        "description": (
            "Manage and run parameterized JSON browser macros with safe {{param}} "
            "substitution (list, save, get, delete, render, run)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "save", "get", "delete", "render", "run"],
                },
                "name": {"type": "string", "description": "Macro identifier slug."},
                "description": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "object"}},
                "defaults": {"type": "object"},
                "params": {"type": "object"},
                "tab_id": {"type": "string"},
                "allow_submit": {"type": "boolean", "default": False},
                "include_delta": {"type": "boolean", "default": False},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cdp_safety_check",
        "description": (
            "Evaluate a URL, page text, and/or planned action against PrivacyShield, "
            "HumanGate, and SubmitGuard offline without touching the browser."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "default": ""},
                "title": {"type": "string", "default": ""},
                "text": {"type": "string", "default": ""},
                "op": {"type": "string", "default": ""},
                "selector": {"type": "string", "default": ""},
                "label": {"type": "string", "default": ""},
                "element_type": {"type": "string", "default": ""},
                "tag": {"type": "string", "default": ""},
                "in_form": {"type": "boolean", "default": False},
                "key": {"type": "string", "default": ""},
                "allow_submit": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "cdp_status",
        "description": (
            "Return server version, CDP endpoint reachability, tracked delta-snapshot "
            "tabs, saved macro count, and active Safety-First policy."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "probe_browser": {
                    "type": "boolean",
                    "description": "Probe http://<host>:<port>/json/version for live status.",
                    "default": True,
                }
            },
            "additionalProperties": False,
        },
    },
]


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _tool_response(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
            }
        ],
        "isError": is_error,
    }


def read_stdio_message(stream: BinaryIO) -> tuple[dict[str, Any], bool] | None:
    """Read one JSON-RPC message from a binary stream (NDJSON or Content-Length).

    Returns ``(message_dict, used_content_length)`` or ``None`` on clean EOF.
    """
    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None
        stripped = raw_line.strip()
        if not stripped:
            continue

        if stripped.lower().startswith(b"content-length:"):
            headers: dict[str, str] = {}
            line = stripped.decode("iso-8859-1")
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
            while True:
                hdr_line = stream.readline()
                if not hdr_line:
                    return None
                if hdr_line in (b"\r\n", b"\n"):
                    break
                decoded = hdr_line.decode("iso-8859-1").strip()
                if ":" in decoded:
                    hk, hv = decoded.split(":", 1)
                    headers[hk.strip().lower()] = hv.strip()
            content_len = int(headers["content-length"])
            body = stream.read(content_len)
            if len(body) < content_len:
                return None
            return json.loads(body.decode("utf-8")), True

        return json.loads(stripped.decode("utf-8")), False


def write_stdio_message(
    stream: BinaryIO,
    message: dict[str, Any],
    *,
    use_content_length: bool = False,
) -> None:
    """Write one JSON-RPC message to a binary stream without polluting stdout."""
    encoded = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if use_content_length:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


class MCPServer:
    """Stateful MCP server managing persistent CDP sessions, deltas, and macros."""

    def __init__(
        self,
        *,
        cdp_host: str = "127.0.0.1",
        cdp_port: int = 9222,
        state_dir: str | Path | None = None,
        policy: SafetyPolicy | None = None,
        tracker: DeltaSnapshotTracker | None = None,
        macro_store: MacroStore | None = None,
    ) -> None:
        self.cdp_host = cdp_host
        self.cdp_port = int(cdp_port)
        self.policy = policy or SafetyPolicy()
        self.tracker = tracker or DeltaSnapshotTracker()
        self.macro_store = macro_store or MacroStore(state_dir=state_dir)
        self.executor = BatchExecutor(policy=self.policy, tracker=self.tracker)
        self._sessions: dict[str, CDPSession] = {}
        self._initialized = False

    async def _get_session(self, tab_id: str | None = None) -> tuple[str, CDPSession]:
        key = tab_id or "__default__"
        existing = self._sessions.get(key)
        if existing is not None and existing.connected:
            return existing.target_id or key, existing

        session = CDPSession(
            host=self.cdp_host,
            port=self.cdp_port,
            target_id=tab_id,
        )
        await session.connect()
        resolved_tab = session.target_id or key
        self._sessions[key] = session
        if resolved_tab != key:
            self._sessions[resolved_tab] = session
        return resolved_tab, session

    async def close(self) -> None:
        """Close all persistent CDP sessions cleanly."""
        seen: set[int] = set()
        for session in list(self._sessions.values()):
            if id(session) not in seen:
                seen.add(id(session))
                await session.close()
        self._sessions.clear()

    async def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request/notification and return response or None."""
        if not isinstance(message, dict):
            return _jsonrpc_error(None, -32600, "Invalid Request: expected JSON object")

        method = message.get("method")
        req_id = message.get("id")
        is_notification = "id" not in message

        if not isinstance(method, str) or not method:
            if is_notification:
                return None
            return _jsonrpc_error(req_id, -32600, "Invalid Request: missing 'method'")

        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if is_notification:
                return None
            return _jsonrpc_error(req_id, -32602, "Invalid params: expected object")

        if method == "notifications/initialized":
            self._initialized = True
            return None

        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_version = str(params.get("protocolVersion", ""))
            negotiated = (
                client_version
                if client_version in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "cdp-batch-mcp",
                        "version": SERVER_VERSION,
                    },
                    "instructions": (
                        "Safety-first zero-dependency CDP batching and delta-snapshot MCP server. "
                        "Use cdp_snapshot(only_changed=true) for compact updates and "
                        "cdp_batch for multi-step single-socket workflows. Never attempt to "
                        "bypass HumanGate CAPTCHA or payment handoffs."
                    ),
                },
            )

        if method == "ping":
            return _jsonrpc_result(req_id, {})

        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": TOOL_DEFINITIONS})

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                return _jsonrpc_error(req_id, -32602, "Invalid tools/call parameters")
            tool_res = await self._dispatch_tool(tool_name, arguments)
            return _jsonrpc_result(req_id, tool_res)

        if is_notification:
            return None
        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")

    async def _dispatch_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "cdp_tabs":
                return await self._tool_tabs(args)
            if name == "cdp_snapshot":
                return await self._tool_snapshot(args)
            if name == "cdp_find":
                return await self._tool_find(args)
            if name == "cdp_batch":
                return await self._tool_batch(args)
            if name == "cdp_macro":
                return await self._tool_macro(args)
            if name == "cdp_safety_check":
                return self._tool_safety_check(args)
            if name == "cdp_status":
                return await self._tool_status(args)
            return _tool_response({"ok": False, "error": f"Unknown tool: {name}"}, is_error=True)
        except (CDPError, KeyError, ValueError, TimeoutError, OSError) as exc:
            return _tool_response({"ok": False, "error": str(exc)}, is_error=True)

    async def _tool_tabs(self, args: dict[str, Any]) -> dict[str, Any]:
        include_all = bool(args.get("include_all", False))
        targets = await async_list_targets(
            self.cdp_host,
            self.cdp_port,
            include_all=include_all,
        )
        tabs = []
        for target in targets:
            decision = self.policy.check_page(url=target.url, title=target.title)
            entry = target.to_dict()
            entry["safety_allowed"] = decision.allowed
            entry["safety_code"] = decision.code
            tabs.append(entry)
        return _tool_response({"ok": True, "count": len(tabs), "tabs": tabs})

    async def _tool_snapshot(self, args: dict[str, Any]) -> dict[str, Any]:
        tab_id_arg = args.get("tab_id")
        only_changed = bool(args.get("only_changed", False))
        max_elements = int(args.get("max_elements", 200))
        reset_baseline = bool(args.get("reset_baseline", False))

        resolved_tab, session = await self._get_session(str(tab_id_arg) if tab_id_arg else None)
        if reset_baseline:
            self.tracker.reset(resolved_tab)

        safety_decision = await self.executor._probe_and_check_page(session)
        if not safety_decision.allowed:
            return _tool_response(
                {
                    "ok": False,
                    "tab_id": resolved_tab,
                    "human_gate_detected": safety_decision.human_gate_detected,
                    "safety_decision": safety_decision.to_dict(),
                },
                is_error=True,
            )

        delta = await capture_snapshot(
            session,
            resolved_tab,
            self.tracker,
            only_changed=only_changed,
            max_elements=max_elements,
        )
        return _tool_response({"ok": True, "snapshot": delta.to_dict()})

    async def _tool_find(self, args: dict[str, Any]) -> dict[str, Any]:
        tab_id_arg = args.get("tab_id")
        refresh = bool(args.get("refresh", True))

        resolved_tab, session = await self._get_session(str(tab_id_arg) if tab_id_arg else None)
        if refresh or self.tracker.get_latest(resolved_tab) is None:
            safety_decision = await self.executor._probe_and_check_page(session)
            if not safety_decision.allowed:
                return _tool_response(
                    {
                        "ok": False,
                        "tab_id": resolved_tab,
                        "human_gate_detected": safety_decision.human_gate_detected,
                        "safety_decision": safety_decision.to_dict(),
                    },
                    is_error=True,
                )
            await capture_snapshot(session, resolved_tab, self.tracker, only_changed=False)

        latest = self.tracker.get_latest(resolved_tab)
        elements = latest.elements if latest is not None else ()
        matches = find_elements(
            elements,
            query=str(args.get("query", "")),
            role=str(args.get("role", "")),
            tag=str(args.get("tag", "")),
            text=str(args.get("text", "")),
            selector=str(args.get("selector", "")),
            visible_only=bool(args.get("visible_only", True)),
            limit=int(args.get("limit", 20)),
        )
        return _tool_response(
            {
                "ok": True,
                "tab_id": resolved_tab,
                "count": len(matches),
                "matches": matches,
            }
        )

    async def _tool_batch(self, args: dict[str, Any]) -> dict[str, Any]:
        steps = args.get("steps")
        if not isinstance(steps, list) or not steps:
            raise ValueError("'steps' must be a non-empty array")
        tab_id_arg = args.get("tab_id")
        allow_submit = bool(args.get("allow_submit", False))
        stop_on_error = bool(args.get("stop_on_error", True))
        include_delta = bool(args.get("include_delta", False))

        resolved_tab, session = await self._get_session(str(tab_id_arg) if tab_id_arg else None)
        result = await self.executor.execute_batch(
            session,
            steps,
            allow_submit=allow_submit,
            stop_on_error=stop_on_error,
            include_delta=include_delta,
            tab_id=resolved_tab,
        )
        return _tool_response(result.to_dict(), is_error=not result.ok)

    async def _tool_macro(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args.get("action", "")).strip().lower()
        if action == "list":
            macros = self.macro_store.list()
            return _tool_response({"ok": True, "count": len(macros), "macros": macros})

        name = str(args.get("name", "")).strip()
        if not name:
            raise ValueError(f"Macro action {action!r} requires 'name'")

        if action == "save":
            steps = args.get("steps")
            if not isinstance(steps, list):
                raise ValueError("Macro 'save' requires 'steps' array")
            record = self.macro_store.save(
                name,
                steps,
                description=str(args.get("description", "")),
                defaults=args.get("defaults") if isinstance(args.get("defaults"), dict) else None,
            )
            return _tool_response({"ok": True, "macro": record})

        if action == "get":
            return _tool_response({"ok": True, "macro": self.macro_store.get(name)})

        if action == "delete":
            deleted = self.macro_store.delete(name)
            return _tool_response({"ok": True, "name": name, "deleted": deleted})

        if action == "render":
            params = args.get("params") if isinstance(args.get("params"), dict) else None
            steps = self.macro_store.render(name, params=params)
            return _tool_response({"ok": True, "name": name, "steps": steps})

        if action == "run":
            params = args.get("params") if isinstance(args.get("params"), dict) else None
            tab_id_arg = args.get("tab_id")
            allow_submit = bool(args.get("allow_submit", False))
            include_delta = bool(args.get("include_delta", False))
            resolved_tab, session = await self._get_session(str(tab_id_arg) if tab_id_arg else None)
            result = await self.macro_store.run(
                name,
                self.executor,
                session,
                params=params,
                allow_submit=allow_submit,
                include_delta=include_delta,
                tab_id=resolved_tab,
            )
            return _tool_response(result.to_dict(), is_error=not result.ok)

        raise ValueError(f"Unsupported macro action: {action!r}")

    def _tool_safety_check(self, args: dict[str, Any]) -> dict[str, Any]:
        url = str(args.get("url", ""))
        title = str(args.get("title", ""))
        text = str(args.get("text", ""))
        page_decision = self.policy.check_page(url=url, title=title, text=text)

        op = str(args.get("op", "")).strip()
        action_decision = None
        if op:
            action_decision = self.policy.submit_guard.check_action(
                op,
                selector=str(args.get("selector", "")),
                label=str(args.get("label", "")),
                element_type=str(args.get("element_type", "")),
                tag=str(args.get("tag", "")),
                in_form=bool(args.get("in_form", False)),
                key=str(args.get("key", "")),
                allow_submit=bool(args.get("allow_submit", False)),
            )

        overall_allowed = page_decision.allowed and (
            action_decision.allowed if action_decision is not None else True
        )
        human_gate = page_decision.human_gate_detected
        payload: dict[str, Any] = {
            "ok": True,
            "allowed": overall_allowed,
            "human_gate_detected": human_gate,
            "page_decision": page_decision.to_dict(),
        }
        if action_decision is not None:
            payload["action_decision"] = action_decision.to_dict()
        return _tool_response(payload)

    async def _tool_status(self, args: dict[str, Any]) -> dict[str, Any]:
        probe = bool(args.get("probe_browser", True))
        cdp_reachable = False
        browser_info: dict[str, Any] | None = None
        probe_error: str | None = None

        if probe:
            try:
                browser_info = await async_get_browser_version(
                    self.cdp_host,
                    self.cdp_port,
                    timeout=1.5,
                )
                cdp_reachable = True
            except (CDPError, OSError, ValueError) as exc:
                probe_error = str(exc)

        payload: dict[str, Any] = {
            "ok": True,
            "server": {
                "name": "cdp-batch-mcp",
                "version": SERVER_VERSION,
                "runtime_dependencies": 0,
            },
            "cdp": {
                "host": self.cdp_host,
                "port": self.cdp_port,
                "reachable": cdp_reachable,
                "active_sessions": len({id(s) for s in self._sessions.values()}),
            },
            "delta_tracker": {
                "tracked_tabs": self.tracker.tracked_tabs(),
            },
            "macros": {
                "state_dir": str(self.macro_store.state_dir),
                "saved_count": len(self.macro_store.list()),
            },
            "safety": self.policy.summary(),
        }
        if browser_info is not None:
            payload["cdp"]["browser"] = browser_info.get("Browser", "")
            payload["cdp"]["protocol_version"] = browser_info.get("Protocol-Version", "")
        if probe_error is not None:
            payload["cdp"]["probe_error"] = probe_error
        return _tool_response(payload)

    async def serve_stdio(
        self,
        in_stream: BinaryIO | None = None,
        out_stream: BinaryIO | None = None,
    ) -> None:
        """Serve JSON-RPC 2.0 MCP requests over stdio until EOF."""
        reader = in_stream or sys.stdin.buffer
        writer = out_stream or sys.stdout.buffer
        try:
            while True:
                try:
                    incoming = await asyncio.to_thread(read_stdio_message, reader)
                except (json.JSONDecodeError, ValueError) as exc:
                    err_resp = _jsonrpc_error(None, -32700, f"Parse error: {exc}")
                    write_stdio_message(writer, err_resp, use_content_length=False)
                    continue

                if incoming is None:
                    break

                message, use_cl = incoming
                response = await self.handle_message(message)
                if response is not None:
                    write_stdio_message(writer, response, use_content_length=use_cl)
        finally:
            await self.close()


def run_stdio_server(
    *,
    cdp_host: str = "127.0.0.1",
    cdp_port: int = 9222,
    state_dir: str | Path | None = None,
    default_allow_submit: bool = False,
) -> int:
    """Configure stderr-only logging and run the stdio MCP server."""
    logging.basicConfig(
        level=logging.WARNING,
        stream=sys.stderr,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    policy = SafetyPolicy(default_allow_submit=default_allow_submit)
    server = MCPServer(
        cdp_host=cdp_host,
        cdp_port=cdp_port,
        state_dir=state_dir,
        policy=policy,
    )
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(server.serve_stdio())
    return 0
