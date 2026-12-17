"""Reproducible offline loopback CDP benchmark and dark-theme SVG generator.

Measures real TCP loopback RFC 6455 WebSocket handshakes, real CDP round-trips,
real wall-clock latency (``ms/step`` and ``actions/sec``), and real serialized
payload bytes / estimated tokens (``bytes / 4``) with zero hardcoded multipliers.
"""

from __future__ import annotations

import asyncio
import json
import platform
import statistics
import time
from dataclasses import dataclass, field
from html import escape as html_escape
from pathlib import Path
from typing import Any

from cdp_batch_mcp.batch import BatchExecutor
from cdp_batch_mcp.cdp import CDPSession
from cdp_batch_mcp.safety import DEFAULT_SENSITIVE_ACTION_KEYWORDS, SafetyPolicy
from cdp_batch_mcp.snapshot import DeltaSnapshotTracker, capture_snapshot, estimate_tokens
from cdp_batch_mcp.ws import LoopbackWebSocketServer, WebSocketClosedError, WebSocketConnection


@dataclass
class MockElement:
    """Mutable interactive DOM element inside the loopback CDP mock server."""

    selector: str
    tag: str
    role: str
    name: str
    text: str = ""
    value: str = ""
    input_type: str = ""
    checked: bool | None = None
    disabled: bool = False
    visible: bool = True
    in_form: bool = True
    href: str = ""
    options: list[tuple[str, str]] = field(default_factory=list)
    rect: dict[str, int] = field(default_factory=lambda: {"x": 24, "y": 40, "w": 240, "h": 34})

    def to_snapshot_dict(self) -> dict[str, Any]:
        val = "[REDACTED]" if (self.input_type == "password" and self.value) else self.value
        return {
            "key": self.selector,
            "tag": self.tag,
            "role": self.role,
            "name": self.name,
            "text": self.text,
            "selector": self.selector,
            "value": val,
            "input_type": self.input_type,
            "checked": self.checked,
            "disabled": self.disabled,
            "visible": self.visible,
            "rect": dict(self.rect),
            "href": self.href,
        }


class MockCDPPage:
    """Stateful 40-element interactive page backing the local loopback CDP server."""

    def __init__(
        self,
        *,
        tab_id: str = "tab-1",
        url: str = "https://sandbox.example.test/workspace/settings",
        title: str = "Workspace Settings — Sandbox App",
    ) -> None:
        self.tab_id = tab_id
        self.url = url
        self.title = title
        self.body_text = "Workspace settings and project configuration form."
        self.captcha_selectors: list[str] = []
        self.iframe_srcs: list[str] = []
        self.scroll_x = 0
        self.scroll_y = 0
        self.focused_selector: str | None = None
        self.elements: dict[str, MockElement] = {}
        self.reset_default_dom()

    def reset_default_dom(self) -> None:
        """Populate a realistic 40-element interactive web application DOM."""
        self.url = "https://sandbox.example.test/workspace/settings"
        self.title = "Workspace Settings — Sandbox App"
        self.body_text = "Workspace settings and project configuration form."
        self.captcha_selectors = []
        self.iframe_srcs = []
        self.scroll_x = 0
        self.scroll_y = 0
        self.focused_selector = None

        items: list[MockElement] = [
            # Primary form inputs (10)
            MockElement("#full-name", "input", "textbox", "Full name", input_type="text"),
            MockElement("#work-email", "input", "textbox", "Work email", input_type="email"),
            MockElement("#org-name", "input", "textbox", "Organization", input_type="text"),
            MockElement("#role-title", "input", "textbox", "Role title", input_type="text"),
            MockElement("#city-input", "input", "textbox", "City", input_type="text"),
            MockElement("#postal-code", "input", "textbox", "Postal code", input_type="text"),
            MockElement("#project-name", "input", "textbox", "Project name", input_type="text"),
            MockElement("#repo-url", "input", "textbox", "Repository URL", input_type="url"),
            MockElement(
                "#timeout-ms",
                "input",
                "textbox",
                "Timeout (ms)",
                value="15000",
                input_type="number",
            ),
            MockElement(
                "#max-elements",
                "input",
                "textbox",
                "Max elements",
                value="100",
                input_type="number",
            ),
            # Textarea & selects (4)
            MockElement("#notes-area", "textarea", "textbox", "Notes"),
            MockElement(
                "#region-select",
                "select",
                "combobox",
                "Region",
                value="us-east",
                options=[("us-east", "US East"), ("eu-west", "EU West"), ("ap-south", "AP South")],
            ),
            MockElement(
                "#plan-select",
                "select",
                "combobox",
                "Tier",
                value="community",
                options=[
                    ("community", "Community"),
                    ("open-source", "Open Source"),
                    ("team", "Team"),
                ],
            ),
            MockElement(
                "#theme-select",
                "select",
                "combobox",
                "Theme",
                value="system",
                options=[("system", "System"), ("light", "Light"), ("dark", "Dark")],
            ),
            # Checkboxes (5)
            MockElement(
                "#opt-telemetry-local",
                "input",
                "checkbox",
                "Local telemetry",
                input_type="checkbox",
                checked=False,
            ),
            MockElement(
                "#opt-delta-snapshots",
                "input",
                "checkbox",
                "Compact delta snapshots",
                input_type="checkbox",
                checked=False,
            ),
            MockElement(
                "#opt-privacy-shield",
                "input",
                "checkbox",
                "Privacy shield",
                input_type="checkbox",
                checked=False,
            ),
            MockElement(
                "#opt-marketing",
                "input",
                "checkbox",
                "Product announcements",
                input_type="checkbox",
                checked=True,
            ),
            MockElement(
                "#opt-strict-utf8",
                "input",
                "checkbox",
                "Strict UTF-8 input",
                input_type="checkbox",
                checked=True,
            ),
            # Tabs, preview & safe buttons (7)
            MockElement(
                "#tab-general",
                "button",
                "tab",
                "General",
                text="General",
                input_type="button",
                in_form=False,
            ),
            MockElement(
                "#tab-advanced",
                "button",
                "tab",
                "Advanced",
                text="Advanced",
                input_type="button",
                in_form=False,
            ),
            MockElement(
                "#tab-macros",
                "button",
                "tab",
                "Macros",
                text="Macros",
                input_type="button",
                in_form=False,
            ),
            MockElement(
                "#btn-preview",
                "button",
                "button",
                "Refresh preview",
                text="Refresh preview",
                input_type="button",
                in_form=False,
            ),
            MockElement(
                "#btn-copy-json",
                "button",
                "button",
                "Copy JSON",
                text="Copy JSON",
                input_type="button",
                in_form=False,
            ),
            MockElement(
                "#preview-card", "div", "region", "Preview card", text="Ready", in_form=False
            ),
            MockElement(
                "#preview-summary",
                "div",
                "status",
                "Preview summary",
                text="Pending preview",
                in_form=False,
            ),
            # Submit & destructive buttons for SubmitGuard testing (2)
            MockElement(
                "#btn-save-submit",
                "button",
                "button",
                "Save changes",
                text="Save changes",
                input_type="submit",
                in_form=True,
            ),
            MockElement(
                "#btn-delete-workspace",
                "button",
                "button",
                "Delete workspace",
                text="Delete workspace",
                input_type="button",
                in_form=False,
            ),
            # Navigation & sidebar links (12) -> total 40 interactive elements
            MockElement(
                "#nav-home",
                "a",
                "link",
                "Dashboard",
                text="Dashboard",
                href="/dashboard",
                in_form=False,
            ),
            MockElement(
                "#nav-sessions",
                "a",
                "link",
                "Sessions",
                text="Sessions",
                href="/sessions",
                in_form=False,
            ),
            MockElement(
                "#nav-snapshots",
                "a",
                "link",
                "Snapshots",
                text="Snapshots",
                href="/snapshots",
                in_form=False,
            ),
            MockElement(
                "#nav-macros", "a", "link", "Macros", text="Macros", href="/macros", in_form=False
            ),
            MockElement(
                "#nav-safety",
                "a",
                "link",
                "Safety Guard",
                text="Safety Guard",
                href="/safety",
                in_form=False,
            ),
            MockElement(
                "#nav-docs",
                "a",
                "link",
                "Documentation",
                text="Documentation",
                href="/docs",
                in_form=False,
            ),
            MockElement(
                "#nav-changelog",
                "a",
                "link",
                "Changelog",
                text="Changelog",
                href="/changelog",
                in_form=False,
            ),
            MockElement(
                "#nav-status",
                "a",
                "link",
                "System Status",
                text="System Status",
                href="/status",
                in_form=False,
            ),
            MockElement(
                "#nav-api",
                "a",
                "link",
                "Protocol Reference",
                text="Protocol Reference",
                href="/protocol",
                in_form=False,
            ),
            MockElement(
                "#nav-shortcuts",
                "a",
                "link",
                "Keyboard Shortcuts",
                text="Keyboard Shortcuts",
                href="/shortcuts",
                in_form=False,
            ),
            MockElement(
                "#nav-export",
                "a",
                "link",
                "Export Config",
                text="Export Config",
                href="/export",
                in_form=False,
            ),
            MockElement(
                "#nav-help",
                "a",
                "link",
                "Help Center",
                text="Help Center",
                href="/help",
                in_form=False,
            ),
        ]
        self.elements = {el.selector: el for el in items}

    def _extract_dom_op_arg(self, expression: str) -> dict[str, Any] | None:
        marker = ")({"
        idx = expression.rfind(marker)
        if idx == -1 or not expression.endswith(")"):
            return None
        json_text = expression[idx + 2 : -1]
        parsed = json.loads(json_text)
        return parsed if isinstance(parsed, dict) else None

    def handle_cdp_command(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Handle a single CDP command against this in-memory page state."""
        if method == "Target.attachToTarget":
            return {"sessionId": f"session-{params.get('targetId', self.tab_id)}"}

        if method == "Page.navigate":
            new_url = str(params.get("url", ""))
            self.url = new_url
            self.title = f"Loaded: {new_url}"
            if "recaptcha" in new_url.lower() or "turnstile" in new_url.lower():
                self.captcha_selectors = [".cf-turnstile"]
            else:
                self.captcha_selectors = []
            return {"frameId": "frame-main-1"}

        if method == "Input.insertText":
            text = str(params.get("text", ""))
            if self.focused_selector and self.focused_selector in self.elements:
                self.elements[self.focused_selector].value += text
            return {}

        if method in ("Input.dispatchMouseEvent", "Input.dispatchKeyEvent"):
            return {}

        if method == "Runtime.evaluate":
            expr = str(params.get("expression", ""))
            value = self._evaluate_expression(expr)
            return {"result": {"type": "object", "value": value}}

        return {}

    def _evaluate_expression(self, expr: str) -> Any:
        if "widgetSelectors" in expr and "iframe_srcs" in expr:
            return {
                "url": self.url,
                "title": self.title,
                "text": self.body_text,
                "selectors": list(self.captcha_selectors),
                "iframe_srcs": list(self.iframe_srcs),
            }

        if "INTERACTIVE_QUERY" in expr and "MAX_ELEMENTS" in expr:
            return {
                "url": self.url,
                "title": self.title,
                "elements": [el.to_snapshot_dict() for el in self.elements.values()],
            }

        arg = self._extract_dom_op_arg(expr)
        if arg is not None:
            return self._execute_dom_op(arg)

        return {"ok": True}

    def _execute_dom_op(self, arg: dict[str, Any]) -> dict[str, Any]:
        if self.captcha_selectors:
            return {
                "ok": False,
                "human_gate_hits": list(self.captcha_selectors),
                "url": self.url,
                "title": self.title,
            }

        op = str(arg.get("op", ""))
        selector = str(arg.get("selector", ""))

        if op == "wait_selector":
            el = self.elements.get(selector)
            if el is None:
                return {"ok": False, "error": f"Timed out waiting for selector: {selector}"}
            if arg.get("visible") and not el.visible:
                return {"ok": False, "error": f"Element not visible: {selector}"}
            return {"ok": True, "found": True}

        if op == "scroll":
            if selector:
                if selector not in self.elements:
                    return {"ok": False, "error": f"Element not found: {selector}"}
                self.scroll_y += 180
                return {"ok": True, "scrolled_to": selector}
            if "x" in arg or "y" in arg:
                self.scroll_x = int(arg.get("x", 0))
                self.scroll_y = int(arg.get("y", 0))
            else:
                self.scroll_x += int(arg.get("delta_x", 0))
                self.scroll_y += int(arg.get("delta_y", 300))
            return {"ok": True, "scroll_x": self.scroll_x, "scroll_y": self.scroll_y}

        if op == "assert":
            if arg.get("url_contains") and str(arg["url_contains"]) not in self.url:
                return {"ok": False, "error": f"URL assertion failed: {self.url}"}
            if selector:
                el = self.elements.get(selector)
                should_exist = arg.get("exists", True) is not False
                if should_exist and el is None:
                    return {"ok": False, "error": f"Assertion failed: missing {selector}"}
                if not should_exist and el is not None:
                    return {"ok": False, "error": f"Assertion failed: unexpected {selector}"}
                if el is not None:
                    if "text_contains" in arg and str(arg["text_contains"]) not in el.text:
                        return {"ok": False, "error": f"Text mismatch on {selector}: {el.text!r}"}
                    if "value_equals" in arg and el.value != str(arg["value_equals"]):
                        return {"ok": False, "error": f"Value mismatch on {selector}: {el.value!r}"}
                    if isinstance(arg.get("checked"), bool) and bool(el.checked) != arg["checked"]:
                        return {"ok": False, "error": f"Checked mismatch on {selector}"}
            return {"ok": True}

        if op == "focus_probe":
            el = (
                self.elements.get(selector)
                if selector
                else self.elements.get(self.focused_selector or "")
            )
            if selector and el is None:
                return {"ok": False, "error": f"Element not found: {selector}"}
            if selector:
                self.focused_selector = selector
            return {
                "ok": True,
                "in_form": bool(el.in_form) if el else False,
                "tag": el.tag if el else "",
                "element_type": el.input_type if el else "",
            }

        el = self.elements.get(selector)
        if el is None:
            return {"ok": False, "error": f"Element not found: {selector}"}

        if op in ("click", "dblclick"):
            keywords = arg.get("sensitive_keywords", list(DEFAULT_SENSITIVE_ACTION_KEYWORDS))
            label = f"{el.name} {el.text}".strip()
            combined = f"{selector} {label}".lower()
            keyword_hit = next(
                (str(kw) for kw in keywords if kw and str(kw).lower() in combined),
                "",
            )
            is_submit_like = (
                el.input_type == "submit"
                or (el.tag == "button" and el.in_form and el.input_type in ("", "submit"))
                or bool(keyword_hit)
            )
            if not arg.get("allow_submit") and is_submit_like:
                return {
                    "ok": False,
                    "submit_intercepted": True,
                    "tag": el.tag,
                    "element_type": el.input_type,
                    "in_form": el.in_form,
                    "label": label,
                    "matched_keyword": keyword_hit,
                }
            self.focused_selector = selector
            if selector == "#btn-preview":
                name_val = self.elements["#full-name"].value
                region_val = self.elements["#region-select"].value
                plan_val = self.elements["#plan-select"].value
                self.elements["#preview-summary"].text = f"{name_val} | {region_val} | {plan_val}"
            elif selector == "#tab-advanced":
                self.elements["#preview-card"].text = "Advanced settings active"
            return {"ok": True, "tag": el.tag, "label": label}

        if op == "fill":
            self.focused_selector = selector
            el.value = str(arg.get("value", ""))
            return {"ok": True, "length": len(el.value)}

        if op == "check":
            el.checked = True
            return {"ok": True, "checked": True}

        if op == "uncheck":
            el.checked = False
            return {"ok": True, "checked": False}

        if op == "select_option":
            matched_val: str | None = None
            matched_lbl = ""
            if "value" in arg:
                for opt_val, opt_lbl in el.options:
                    if opt_val == str(arg["value"]):
                        matched_val, matched_lbl = opt_val, opt_lbl
                        break
            if matched_val is None and "label" in arg:
                target = str(arg["label"]).strip().lower()
                for opt_val, opt_lbl in el.options:
                    if opt_lbl.strip().lower() == target:
                        matched_val, matched_lbl = opt_val, opt_lbl
                        break
            if matched_val is None:
                return {"ok": False, "error": f"Option not found in {selector}"}
            el.value = matched_val
            return {"ok": True, "value": matched_val, "label": matched_lbl}

        if op == "extract":
            attr = str(arg.get("attribute", "text"))
            if attr == "text":
                val = el.text
            elif attr == "value":
                val = "[REDACTED]" if el.input_type == "password" else el.value
            elif attr == "href":
                val = el.href
            else:
                val = el.text
            return {"ok": True, "value": val}

        return {"ok": False, "error": f"Unsupported DOM op: {op}"}


def create_loopback_cdp_server(page: MockCDPPage) -> LoopbackWebSocketServer:
    """Create a loopback HTTP + RFC 6455 WebSocket mock CDP server for ``page``."""
    server_holder: list[LoopbackWebSocketServer] = []

    async def http_handler(_method: str, path: str) -> tuple[int, str, bytes]:
        srv = server_holder[0]
        base_ws = f"ws://{srv.host}:{srv.port}"
        if path == "/json/version":
            payload = {
                "Browser": "CDPBatchMockChrome/132.0",
                "Protocol-Version": "1.3",
                "webSocketDebuggerUrl": f"{base_ws}/devtools/browser/mock",
            }
            return 200, "application/json", json.dumps(payload).encode("utf-8")
        if path in ("/json/list", "/json"):
            payload = [
                {
                    "id": page.tab_id,
                    "title": page.title,
                    "type": "page",
                    "url": page.url,
                    "webSocketDebuggerUrl": f"{base_ws}/devtools/page/{page.tab_id}",
                }
            ]
            return 200, "application/json", json.dumps(payload).encode("utf-8")
        return 404, "application/json", b'{"error":"not_found"}'

    async def ws_handler(_path: str, conn: WebSocketConnection) -> None:
        while not conn.closed:
            try:
                raw_msg = await conn.recv_text(timeout=10.0)
            except (WebSocketClosedError, TimeoutError):
                break
            req = json.loads(raw_msg)
            cmd_id = req.get("id")
            method = str(req.get("method", ""))
            params = req.get("params") if isinstance(req.get("params"), dict) else {}
            result = page.handle_cdp_command(method, params)
            reply: dict[str, Any] = {"id": cmd_id, "result": result}
            if "sessionId" in req:
                reply["sessionId"] = req["sessionId"]
            await conn.send_text(json.dumps(reply, separators=(",", ":"), ensure_ascii=False))

    srv = LoopbackWebSocketServer(ws_handler, http_handler=http_handler, host="127.0.0.1", port=0)
    server_holder.append(srv)
    return srv


def build_benchmark_workflow(steps_count: int = 25) -> list[dict[str, Any]]:
    """Build a realistic 25-step interactive form + delta verification workflow."""
    canonical_steps: list[dict[str, Any]] = [
        {"op": "wait_selector", "selector": "#full-name", "timeout_ms": 2000},
        {"op": "fill", "selector": "#full-name", "value": "Ada Lovelace"},
        {"op": "fill", "selector": "#work-email", "value": "ada@analytical.example"},
        {"op": "fill", "selector": "#org-name", "value": "Analytical Engine Lab"},
        {"op": "fill", "selector": "#role-title", "value": "Principal Systems Engineer"},
        {"op": "fill", "selector": "#city-input", "value": "London"},
        {"op": "fill", "selector": "#postal-code", "value": "SW1A 1AA"},
        {"op": "fill", "selector": "#project-name", "value": "cdp-batch-mcp"},
        {
            "op": "fill",
            "selector": "#repo-url",
            "value": "https://github.com/Kamer96/cdp-batch-mcp",
        },
        {"op": "select_option", "selector": "#region-select", "value": "eu-west"},
        {"op": "select_option", "selector": "#plan-select", "value": "open-source"},
        {"op": "select_option", "selector": "#theme-select", "value": "dark"},
        {"op": "check", "selector": "#opt-telemetry-local"},
        {"op": "check", "selector": "#opt-delta-snapshots"},
        {"op": "check", "selector": "#opt-privacy-shield"},
        {"op": "uncheck", "selector": "#opt-marketing"},
        {"op": "click", "selector": "#tab-advanced"},
        {"op": "fill", "selector": "#timeout-ms", "value": "5000"},
        {"op": "fill", "selector": "#max-elements", "value": "200"},
        {"op": "type", "selector": "#notes-area", "text": "Zero-dependency CDP batching test"},
        {"op": "scroll", "selector": "#preview-card"},
        {"op": "click", "selector": "#btn-preview"},
        {"op": "assert", "selector": "#full-name", "value_equals": "Ada Lovelace"},
        {"op": "assert", "selector": "#opt-delta-snapshots", "checked": True},
        {"op": "extract", "selector": "#preview-summary", "save_as": "summary"},
    ]
    if steps_count <= len(canonical_steps):
        return canonical_steps[: max(1, steps_count)]
    extended = list(canonical_steps)
    while len(extended) < steps_count:
        extended.append(
            {"op": "fill", "selector": "#notes-area", "value": f"Revision {len(extended)}"}
        )
    return extended


async def _measure_baseline_once(
    ws_url: str,
    page: MockCDPPage,
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    """Measure step-by-step workflow: 1 new WebSocket + full snapshot per step."""
    page.reset_default_dom()
    policy = SafetyPolicy()
    executor = BatchExecutor(policy=policy)
    tracker = DeltaSnapshotTracker()

    ws_handshakes = 0
    total_round_trips = 0
    total_wire_bytes = 0
    total_snapshot_bytes = 0

    started = time.perf_counter()
    for step in steps:
        async with CDPSession(ws_url=ws_url, target_id=page.tab_id) as session:
            ws_handshakes += 1
            res = await executor.execute_batch(
                session,
                [step],
                probe_initial_page=False,
            )
            if not res.ok:
                raise RuntimeError(f"Baseline step failed: {res.error}")
            snap = await capture_snapshot(session, page.tab_id, tracker, only_changed=False)
            snap_json = json.dumps(snap.to_dict(), separators=(",", ":"), ensure_ascii=False)
            total_snapshot_bytes += len(snap_json.encode("utf-8"))
            total_round_trips += session.round_trips
            total_wire_bytes += session.bytes_sent + session.bytes_received

    elapsed_sec = max(time.perf_counter() - started, 1e-9)
    elapsed_ms = elapsed_sec * 1000.0
    step_count = len(steps)
    return {
        "elapsed_ms": elapsed_ms,
        "ms_per_step": elapsed_ms / step_count,
        "actions_per_sec": step_count / elapsed_sec,
        "ws_handshakes": ws_handshakes,
        "cdp_round_trips": total_round_trips,
        "wire_bytes": total_wire_bytes,
        "snapshot_payload_bytes": total_snapshot_bytes,
        "estimated_tokens": estimate_tokens(b"x" * total_snapshot_bytes),
    }


async def _measure_batched_once(
    ws_url: str,
    page: MockCDPPage,
    steps: list[dict[str, Any]],
) -> dict[str, Any]:
    """Measure single-socket CDP batch + compact delta snapshot workflow."""
    page.reset_default_dom()
    policy = SafetyPolicy()
    tracker = DeltaSnapshotTracker()
    executor = BatchExecutor(policy=policy, tracker=tracker)

    started = time.perf_counter()
    async with CDPSession(ws_url=ws_url, target_id=page.tab_id) as session:
        baseline_snap = await capture_snapshot(session, page.tab_id, tracker, only_changed=False)
        baseline_bytes = len(
            json.dumps(baseline_snap.to_dict(), separators=(",", ":"), ensure_ascii=False).encode(
                "utf-8"
            )
        )
        res = await executor.execute_batch(
            session,
            steps,
            include_delta=True,
            tab_id=page.tab_id,
            probe_initial_page=True,
        )
        if not res.ok or res.delta_snapshot is None:
            raise RuntimeError(f"Batched CDP run failed: {res.error}")
        delta_bytes = len(
            json.dumps(res.delta_snapshot, separators=(",", ":"), ensure_ascii=False).encode(
                "utf-8"
            )
        )
        total_round_trips = session.round_trips
        total_wire_bytes = session.bytes_sent + session.bytes_received
        delta_changed_count = len(res.delta_snapshot.get("changed", []))

    elapsed_sec = max(time.perf_counter() - started, 1e-9)
    elapsed_ms = elapsed_sec * 1000.0
    step_count = len(steps)
    combined_context_bytes = baseline_bytes + delta_bytes
    return {
        "elapsed_ms": elapsed_ms,
        "ms_per_step": elapsed_ms / step_count,
        "actions_per_sec": step_count / elapsed_sec,
        "ws_handshakes": 1,
        "cdp_round_trips": total_round_trips,
        "wire_bytes": total_wire_bytes,
        "baseline_snapshot_bytes": baseline_bytes,
        "delta_snapshot_bytes": delta_bytes,
        "snapshot_payload_bytes": combined_context_bytes,
        "estimated_tokens": estimate_tokens(b"x" * combined_context_bytes),
        "delta_only_tokens": estimate_tokens(b"x" * delta_bytes),
        "delta_changed_nodes": delta_changed_count,
    }


def _aggregate_runs(samples: list[dict[str, Any]]) -> dict[str, Any]:
    elapsed_ms = round(statistics.median(s["elapsed_ms"] for s in samples), 3)
    ms_per_step = round(statistics.median(s["ms_per_step"] for s in samples), 3)
    actions_per_sec = round(statistics.median(s["actions_per_sec"] for s in samples), 2)
    ref = samples[0]
    out: dict[str, Any] = {
        "elapsed_ms": elapsed_ms,
        "ms_per_step": ms_per_step,
        "actions_per_sec": actions_per_sec,
        "ws_handshakes": int(ref["ws_handshakes"]),
        "cdp_round_trips": int(ref["cdp_round_trips"]),
        "wire_bytes": int(ref["wire_bytes"]),
        "snapshot_payload_bytes": int(ref["snapshot_payload_bytes"]),
        "estimated_tokens": int(ref["estimated_tokens"]),
    }
    for extra in (
        "baseline_snapshot_bytes",
        "delta_snapshot_bytes",
        "delta_only_tokens",
        "delta_changed_nodes",
    ):
        if extra in ref:
            out[extra] = int(ref[extra])
    return out


async def run_benchmark_async(*, steps_count: int = 25, runs: int = 3) -> dict[str, Any]:
    """Run the reproducible offline loopback benchmark and return measured metrics."""
    effective_runs = max(1, int(runs))
    steps = build_benchmark_workflow(steps_count=steps_count)
    page = MockCDPPage()

    async with create_loopback_cdp_server(page) as server:
        ws_url = f"ws://{server.host}:{server.port}/devtools/page/{page.tab_id}"

        # Warmup pass (excluded from reported timings)
        await _measure_baseline_once(ws_url, page, steps)
        await _measure_batched_once(ws_url, page, steps)

        baseline_samples: list[dict[str, Any]] = []
        batched_samples: list[dict[str, Any]] = []
        for _ in range(effective_runs):
            baseline_samples.append(await _measure_baseline_once(ws_url, page, steps))
            batched_samples.append(await _measure_batched_once(ws_url, page, steps))

    baseline = _aggregate_runs(baseline_samples)
    batched = _aggregate_runs(batched_samples)

    latency_speedup = round(baseline["elapsed_ms"] / max(batched["elapsed_ms"], 1e-6), 2)
    payload_reduction_pct = round(
        (1.0 - (batched["snapshot_payload_bytes"] / max(baseline["snapshot_payload_bytes"], 1)))
        * 100.0,
        1,
    )
    delta_only_reduction_pct = round(
        (1.0 - (batched["delta_snapshot_bytes"] / max(baseline["snapshot_payload_bytes"], 1)))
        * 100.0,
        1,
    )
    rt_reduction_pct = round(
        (1.0 - (batched["cdp_round_trips"] / max(baseline["cdp_round_trips"], 1))) * 100.0,
        1,
    )
    handshake_reduction_pct = round(
        (1.0 - (batched["ws_handshakes"] / max(baseline["ws_handshakes"], 1))) * 100.0,
        1,
    )

    return {
        "benchmark": "cdp-batch-mcp-loopback",
        "steps": len(steps),
        "dom_elements": len(page.elements),
        "measured_runs": effective_runs,
        "aggregation": "median",
        "environment": {
            "python": platform.python_version(),
            "system": platform.system(),
            "runtime_dependencies": 0,
        },
        "baseline": baseline,
        "batched": batched,
        "comparison": {
            "latency_speedup_x": latency_speedup,
            "handshake_reduction_pct": handshake_reduction_pct,
            "cdp_round_trip_reduction_pct": rt_reduction_pct,
            "context_payload_reduction_pct": payload_reduction_pct,
            "delta_only_payload_reduction_pct": delta_only_reduction_pct,
        },
    }


def run_benchmark(*, steps_count: int = 25, runs: int = 3) -> dict[str, Any]:
    """Synchronous entry point for running the local loopback benchmark."""
    return asyncio.run(run_benchmark_async(steps_count=steps_count, runs=runs))


def render_benchmark_svg(report: dict[str, Any]) -> str:
    """Render a crisp dark-theme SVG chart (#101c2e / #4bdfc0 / #ffa571) from real data."""
    base = report["baseline"]
    batched = report["batched"]
    comp = report["comparison"]
    env = report["environment"]
    steps = report["steps"]
    dom_n = report["dom_elements"]

    bar_max_w = 430.0

    def _bar_w(val: float, max_val: float) -> float:
        if max_val <= 0:
            return 8.0
        return max(8.0, round((val / max_val) * bar_max_w, 1))

    max_ms = max(float(base["elapsed_ms"]), float(batched["elapsed_ms"]), 0.001)
    max_kb = max(
        float(base["snapshot_payload_bytes"]), float(batched["snapshot_payload_bytes"]), 1.0
    )
    max_rt = max(
        float(base["cdp_round_trips"] + base["ws_handshakes"]),
        float(batched["cdp_round_trips"] + batched["ws_handshakes"]),
        1.0,
    )

    base_ms_w = _bar_w(float(base["elapsed_ms"]), max_ms)
    batched_ms_w = _bar_w(float(batched["elapsed_ms"]), max_ms)

    base_kb = base["snapshot_payload_bytes"] / 1024.0
    batched_kb = batched["snapshot_payload_bytes"] / 1024.0
    delta_kb = batched["delta_snapshot_bytes"] / 1024.0
    base_kb_w = _bar_w(float(base["snapshot_payload_bytes"]), max_kb)
    batched_kb_w = _bar_w(float(batched["snapshot_payload_bytes"]), max_kb)

    base_ops_rt = base["cdp_round_trips"] + base["ws_handshakes"]
    batched_ops_rt = batched["cdp_round_trips"] + batched["ws_handshakes"]
    base_rt_w = _bar_w(float(base_ops_rt), max_rt)
    batched_rt_w = _bar_w(float(batched_ops_rt), max_rt)

    subtitle = html_escape(
        f"{steps}-step form workflow ({dom_n} DOM nodes) · "
        f"Loopback RFC 6455 WS + CDP · Median of {report['measured_runs']} runs"
    )
    footer = html_escape(
        f"Reproduce offline in <2s: cdp-batch-mcp benchmark --svg docs/benchmark.svg  |  "
        f"Python {env['python']} ({env['system']}) · 0 runtime deps"
    )

    sans = '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif'
    mono = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"

    kpi1_val = f"{comp['latency_speedup_x']:.2f}x faster"
    kpi1_sub = f"{batched['ms_per_step']:.2f} ms/step · {batched['actions_per_sec']:,.0f} act/s"
    kpi2_val = f"-{comp['context_payload_reduction_pct']:.1f}%"
    kpi2_sub = f"{batched['estimated_tokens']:,} vs {base['estimated_tokens']:,} est. tokens"
    kpi3_val = f"{batched['ws_handshakes']} vs {base['ws_handshakes']} WS"
    kpi3_sub = f"{batched['cdp_round_trips']} vs {base['cdp_round_trips']} CDP round-trips"

    base_ms_lbl = f"{base['elapsed_ms']:.2f} ms ({base['ms_per_step']:.2f} ms/step)"
    batched_ms_lbl = f"{batched['elapsed_ms']:.2f} ms ({batched['ms_per_step']:.2f} ms/step)"
    base_kb_lbl = f"{base_kb:.1f} KB (~{base['estimated_tokens']:,} tok)"
    batched_kb_lbl = (
        f"{batched_kb:.1f} KB (delta: {delta_kb:.1f} KB · ~{batched['delta_only_tokens']:,} tok)"
    )
    base_rt_lbl = (
        f"{base_ops_rt} total ({base['ws_handshakes']} WS + {base['cdp_round_trips']} CDP)"
    )
    batched_rt_lbl = (
        f"{batched_ops_rt} total ({batched['ws_handshakes']} WS + {batched['cdp_round_trips']} CDP)"
    )

    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 880 492"',
        ' width="880" height="492" role="img"',
        ' aria-label="cdp-batch-mcp local loopback benchmark">\n',
        "  <defs>\n",
        '    <linearGradient id="bgGrad" x1="0%" y1="0%" x2="100%" y2="100%">\n',
        '      <stop offset="0%" stop-color="#101c2e"/>\n',
        '      <stop offset="100%" stop-color="#0b1422"/>\n',
        "    </linearGradient>\n",
        "    <style>\n",
        f"      .title {{ font: 700 19px {sans}; fill: #eef4fb; }}\n",
        f"      .sub {{ font: 400 12px {sans}; fill: #9ab0cc; }}\n",
        f"      .kpi-lbl {{ font: 600 11px {sans}; fill: #9ab0cc; letter-spacing: 0.6px; }}\n",
        f"      .kpi-val {{ font: 700 24px {mono}; fill: #4bdfc0; }}\n",
        f"      .kpi-sub {{ font: 400 11px {mono}; fill: #c8d8ec; }}\n",
        f"      .sec-lbl {{ font: 600 13px {sans}; fill: #eef4fb; }}\n",
        f"      .bar-lbl {{ font: 500 11.5px {mono}; fill: #c8d8ec; }}\n",
        f"      .val-lbl {{ font: 600 11.5px {mono}; fill: #eef4fb; }}\n",
        f"      .foot {{ font: 400 11px {mono}; fill: #7f97b7; }}\n",
        "    </style>\n",
        "  </defs>\n\n",
        '  <rect x="0" y="0" width="880" height="492" rx="14"',
        ' fill="url(#bgGrad)" stroke="#1f3352" stroke-width="1.5"/>\n\n',
        '  <text x="28" y="36" class="title">',
        "cdp-batch-mcp — Reproducible Local Loopback Benchmark</text>\n",
        f'  <text x="28" y="56" class="sub">{subtitle}</text>\n\n',
        "  <!-- Legend (dedicated horizontal row below subtitle) -->\n",
        '  <rect x="28" y="70" width="12" height="12" rx="3" fill="#ffa571"/>\n',
        '  <text x="46" y="80" class="sub">Step-by-step + full snapshot</text>\n',
        '  <rect x="260" y="70" width="12" height="12" rx="3" fill="#4bdfc0"/>\n',
        '  <text x="278" y="80" class="sub">',
        "Single-socket CDP batch + compact delta</text>\n\n",
        "  <!-- 3 KPI Cards -->\n",
        '  <rect x="28" y="100" width="262" height="84" rx="10"',
        ' fill="#15253d" stroke="#223a5e" stroke-width="1"/>\n',
        '  <text x="44" y="122" class="kpi-lbl">WALL-CLOCK SPEEDUP</text>\n',
        f'  <text x="44" y="152" class="kpi-val">{kpi1_val}</text>\n',
        f'  <text x="44" y="172" class="kpi-sub">{kpi1_sub}</text>\n\n',
        '  <rect x="309" y="100" width="262" height="84" rx="10"',
        ' fill="#15253d" stroke="#223a5e" stroke-width="1"/>\n',
        '  <text x="325" y="122" class="kpi-lbl">CONTEXT PAYLOAD SAVED</text>\n',
        f'  <text x="325" y="152" class="kpi-val">{kpi2_val}</text>\n',
        f'  <text x="325" y="172" class="kpi-sub">{kpi2_sub}</text>\n\n',
        '  <rect x="590" y="100" width="262" height="84" rx="10"',
        ' fill="#15253d" stroke="#223a5e" stroke-width="1"/>\n',
        '  <text x="606" y="122" class="kpi-lbl">WS HANDSHAKES &amp; CDP RTs</text>\n',
        f'  <text x="606" y="152" class="kpi-val">{kpi3_val}</text>\n',
        f'  <text x="606" y="172" class="kpi-sub">{kpi3_sub}</text>\n\n',
        "  <!-- Bar Panel -->\n",
        '  <rect x="28" y="200" width="824" height="248" rx="10"',
        ' fill="#132136" stroke="#1f3352" stroke-width="1"/>\n\n',
        "  <!-- Section 1: Latency -->\n",
        '  <text x="46" y="226" class="sec-lbl">',
        "1. Total Wall-Clock Latency (lower is better)</text>\n",
        '  <text x="46" y="248" class="bar-lbl">Step-by-step</text>\n',
        f'  <rect x="158" y="236" width="{base_ms_w}" height="16" rx="4" fill="#ffa571"/>\n',
        f'  <text x="{166 + base_ms_w:.1f}" y="248" class="val-lbl">{base_ms_lbl}</text>\n\n',
        '  <text x="46" y="272" class="bar-lbl">Batched CDP</text>\n',
        f'  <rect x="158" y="260" width="{batched_ms_w}" height="16" rx="4" fill="#4bdfc0"/>\n',
        f'  <text x="{166 + batched_ms_w:.1f}" y="272" class="val-lbl">{batched_ms_lbl}</text>\n\n',
        "  <!-- Section 2: Serialized Context Bytes -->\n",
        '  <text x="46" y="308" class="sec-lbl">',
        "2. Serialized Snapshot Context Returned to Agent (lower is better)</text>\n",
        f'  <text x="46" y="330" class="bar-lbl">{steps} full snaps</text>\n',
        f'  <rect x="158" y="318" width="{base_kb_w}" height="16" rx="4" fill="#ffa571"/>\n',
        f'  <text x="{166 + base_kb_w:.1f}" y="330" class="val-lbl">{base_kb_lbl}</text>\n\n',
        '  <text x="46" y="354" class="bar-lbl">Base + Delta</text>\n',
        f'  <rect x="158" y="342" width="{batched_kb_w}" height="16" rx="4" fill="#4bdfc0"/>\n',
        f'  <text x="{166 + batched_kb_w:.1f}" y="354" class="val-lbl">{batched_kb_lbl}</text>\n\n',
        "  <!-- Section 3: Protocol Round-Trips -->\n",
        '  <text x="46" y="390" class="sec-lbl">',
        "3. Total Protocol Trips: WS Handshakes + CDP Commands (lower is better)</text>\n",
        '  <text x="46" y="412" class="bar-lbl">Step-by-step</text>\n',
        f'  <rect x="158" y="400" width="{base_rt_w}" height="16" rx="4" fill="#ffa571"/>\n',
        f'  <text x="{166 + base_rt_w:.1f}" y="412" class="val-lbl">{base_rt_lbl}</text>\n\n',
        '  <text x="46" y="436" class="bar-lbl">Batched CDP</text>\n',
        f'  <rect x="158" y="424" width="{batched_rt_w}" height="16" rx="4" fill="#4bdfc0"/>\n',
        f'  <text x="{166 + batched_rt_w:.1f}" y="436" class="val-lbl">{batched_rt_lbl}</text>\n\n',
        "  <!-- Footer -->\n",
        f'  <text x="28" y="472" class="foot">{footer}</text>\n',
        "</svg>\n",
    ]
    return "".join(parts)


def write_benchmark_svg(report: dict[str, Any], svg_path: str | Path) -> Path:
    """Write the rendered benchmark SVG to ``svg_path`` (creating parent dirs)."""
    out_path = Path(svg_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_benchmark_svg(report), encoding="utf-8")
    return out_path
