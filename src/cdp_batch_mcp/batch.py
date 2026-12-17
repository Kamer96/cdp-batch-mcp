"""Single-socket declarative CDP batch executor with Safety-First enforcement.

Supports 14 declarative operations over one persistent ``CDPSession`` WebSocket:
``navigate``, ``wait_selector``, ``click``, ``dblclick``, ``fill``, ``type``,
``key``, ``check``, ``uncheck``, ``select_option``, ``scroll``, ``extract``,
``assert``, and ``sleep``.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from cdp_batch_mcp.cdp import CDPError, CDPSession
from cdp_batch_mcp.safety import (
    DEFAULT_SENSITIVE_ACTION_KEYWORDS,
    HUMAN_GATE_PROBE_JS,
    SafetyDecision,
    SafetyPolicy,
)
from cdp_batch_mcp.snapshot import DeltaSnapshot, DeltaSnapshotTracker, capture_snapshot

SUPPORTED_OPS: frozenset[str] = frozenset(
    {
        "navigate",
        "wait_selector",
        "click",
        "dblclick",
        "fill",
        "type",
        "key",
        "check",
        "uncheck",
        "select_option",
        "scroll",
        "extract",
        "assert",
        "sleep",
    }
)

MAX_SLEEP_MS = 30_000
MAX_WAIT_TIMEOUT_MS = 30_000

_DOM_OP_RUNNER_JS = r"""async (__arg) => {
  const CAPTCHA_SELECTORS = [
    '.g-recaptcha',
    '#recaptcha',
    'iframe[src*="recaptcha"]',
    '.h-captcha',
    'iframe[src*="hcaptcha"]',
    '.cf-turnstile',
    'iframe[src*="challenges.cloudflare.com"]',
    'iframe[src*="arkoselabs"]',
    'altcha-widget'
  ];

  const detectHumanGate = () => {
    const hits = [];
    for (const sel of CAPTCHA_SELECTORS) {
      try {
        if (document.querySelector(sel)) hits.push(sel);
      } catch (_err) {
        // Ignore invalid selector in exotic documents
      }
    }
    return hits;
  };

  const humanGateHits = detectHumanGate();
  if (humanGateHits.length > 0) {
    return {
      ok: false,
      human_gate_hits: humanGateHits,
      url: String(window.location && window.location.href || ''),
      title: String(document.title || '')
    };
  }

  const setNativeValue = (el, value) => {
    const tag = el.tagName.toLowerCase();
    const proto = tag === 'textarea'
      ? window.HTMLTextAreaElement && window.HTMLTextAreaElement.prototype
      : tag === 'select'
        ? window.HTMLSelectElement && window.HTMLSelectElement.prototype
        : window.HTMLInputElement && window.HTMLInputElement.prototype;
    const desc = proto ? Object.getOwnPropertyDescriptor(proto, 'value') : null;
    if (desc && typeof desc.set === 'function') {
      desc.set.call(el, value);
    } else {
      el.value = value;
    }
  };

  const getLabel = (el) => {
    const parts = [
      el.getAttribute('aria-label') || '',
      el.getAttribute('title') || '',
      el.getAttribute('value') || '',
      (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim()
    ];
    return parts.filter(Boolean).join(' ').slice(0, 160);
  };

  const isVisible = (el) => {
    const style = window.getComputedStyle ? window.getComputedStyle(el) : null;
    const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : { width: 1, height: 1 };
    const shown = !style || (
      style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0'
    );
    return Boolean(shown && (rect.width > 0 || rect.height > 0));
  };

  const op = __arg.op;

  if (op === 'wait_selector') {
    const timeoutMs = Number(__arg.timeout_ms || 5000);
    const requireVisible = Boolean(__arg.visible);
    const deadline = Date.now() + timeoutMs;
    while (Date.now() <= deadline) {
      const el = document.querySelector(__arg.selector);
      if (el && (!requireVisible || isVisible(el))) {
        return { ok: true, found: true };
      }
      await new Promise((resolve) => setTimeout(resolve, 25));
    }
    return { ok: false, error: `Timed out waiting for selector: ${__arg.selector}` };
  }

  if (op === 'scroll') {
    if (__arg.selector) {
      const el = document.querySelector(__arg.selector);
      if (!el) return { ok: false, error: `Element not found: ${__arg.selector}` };
      el.scrollIntoView({ block: 'center', inline: 'nearest' });
      return { ok: true, scrolled_to: __arg.selector };
    }
    if (typeof __arg.x === 'number' || typeof __arg.y === 'number') {
      window.scrollTo(Number(__arg.x || 0), Number(__arg.y || 0));
    } else {
      window.scrollBy(Number(__arg.delta_x || 0), Number(__arg.delta_y || 300));
    }
    return {
      ok: true,
      scroll_x: Math.round(window.scrollX || 0),
      scroll_y: Math.round(window.scrollY || 0)
    };
  }

  if (op === 'assert') {
    const href = String(window.location && window.location.href || '');
    if (__arg.url_contains && !href.includes(String(__arg.url_contains))) {
      return {
        ok: false,
        error: `URL assertion failed: ${href} does not contain ${__arg.url_contains}`
      };
    }
    if (__arg.selector) {
      const el = document.querySelector(__arg.selector);
      const shouldExist = __arg.exists !== false;
      if (shouldExist && !el) {
        return { ok: false, error: `Assertion failed: selector not found (${__arg.selector})` };
      }
      if (!shouldExist && el) {
        return {
          ok: false,
          error: `Assertion failed: selector unexpectedly exists (${__arg.selector})`
        };
      }
      if (el) {
        if (__arg.text_contains !== undefined) {
          const txt = (el.innerText || el.textContent || '').trim();
          if (!txt.includes(String(__arg.text_contains))) {
            return {
              ok: false,
              error: `Text assertion failed on ${__arg.selector}: got ${txt.slice(0, 120)}`
            };
          }
        }
        if (__arg.value_equals !== undefined) {
          const val = String(el.value !== undefined ? el.value : '');
          if (val !== String(__arg.value_equals)) {
            const msg = `Value mismatch on ${__arg.selector}: expected ${__arg.value_equals}`;
            return { ok: false, error: `${msg}, got ${val}` };
          }
        }
        if (typeof __arg.checked === 'boolean' && Boolean(el.checked) !== __arg.checked) {
          return {
            ok: false,
            error: `Checked assertion failed on ${__arg.selector}: expected ${__arg.checked}`
          };
        }
      }
    }
    return { ok: true };
  }

  if (op === 'focus_probe') {
    let el = null;
    if (__arg.selector) {
      el = document.querySelector(__arg.selector);
      if (!el) return { ok: false, error: `Element not found: ${__arg.selector}` };
      el.focus();
    } else {
      el = document.activeElement;
    }
    const inForm = Boolean(el && typeof el.closest === 'function' && el.closest('form'));
    return {
      ok: true,
      in_form: inForm,
      tag: el ? el.tagName.toLowerCase() : '',
      element_type: el ? (el.getAttribute('type') || '').toLowerCase() : ''
    };
  }

  const el = document.querySelector(__arg.selector);
  if (!el) {
    return { ok: false, error: `Element not found: ${__arg.selector}` };
  }

  if (op === 'click' || op === 'dblclick') {
    const tag = el.tagName.toLowerCase();
    const elementType = (el.getAttribute('type') || '').toLowerCase();
    const inForm = Boolean(typeof el.closest === 'function' && el.closest('form'));
    const label = getLabel(el);
    const kws = Array.isArray(__arg.sensitive_keywords) ? __arg.sensitive_keywords : [];
    const combinedLabel = `${__arg.selector || ''} ${label}`.toLowerCase();
    const keywordHit =
      kws.find((kw) => kw && combinedLabel.includes(String(kw).toLowerCase())) || '';
    const isSubmitLike = (
      elementType === 'submit' ||
      (tag === 'button' && inForm && (elementType === '' || elementType === 'submit')) ||
      Boolean(keywordHit)
    );
    if (!__arg.allow_submit && isSubmitLike) {
      return {
        ok: false,
        submit_intercepted: true,
        tag,
        element_type: elementType,
        in_form: inForm,
        label,
        matched_keyword: keywordHit
      };
    }
    if (typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ block: 'center', inline: 'nearest' });
    }
    el.focus();
    el.click();
    if (op === 'dblclick') {
      el.dispatchEvent(new MouseEvent('dblclick', { bubbles: true, cancelable: true }));
    }
    return { ok: true, tag, label };
  }

  if (op === 'fill') {
    if (typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ block: 'center', inline: 'nearest' });
    }
    el.focus();
    setNativeValue(el, String(__arg.value ?? ''));
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return { ok: true, length: String(__arg.value ?? '').length };
  }

  if (op === 'check' || op === 'uncheck') {
    const desired = op === 'check';
    if (Boolean(el.checked) !== desired) {
      el.checked = desired;
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
    }
    return { ok: true, checked: Boolean(el.checked) };
  }

  if (op === 'select_option') {
    const options = Array.from(el.options || []);
    let matched = null;
    if (__arg.value !== undefined) {
      matched = options.find((opt) => opt.value === String(__arg.value));
    }
    if (!matched && __arg.label !== undefined) {
      const targetLabel = String(__arg.label).trim().toLowerCase();
      matched = options.find((opt) => (opt.textContent || '').trim().toLowerCase() === targetLabel);
    }
    if (!matched) {
      return { ok: false, error: `Option not found in ${__arg.selector}` };
    }
    setNativeValue(el, matched.value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return { ok: true, value: matched.value, label: (matched.textContent || '').trim() };
  }

  if (op === 'extract') {
    const attr = String(__arg.attribute || 'text');
    let extracted = '';
    if (attr === 'text') {
      extracted = (el.innerText || el.textContent || '').trim();
    } else if (attr === 'value') {
      const t = (el.getAttribute('type') || '').toLowerCase();
      extracted = t === 'password' ? '[REDACTED]' : String(el.value ?? '');
    } else if (attr === 'innerHTML') {
      extracted = String(el.innerHTML || '');
    } else if (attr === 'outerHTML') {
      extracted = String(el.outerHTML || '');
    } else {
      extracted = String(el.getAttribute(attr) ?? '');
    }
    return { ok: true, value: extracted };
  }

  return { ok: false, error: `Unsupported DOM op: ${op}` };
}"""


def build_dom_op_expression(payload: dict[str, Any]) -> str:
    """Wrap a JSON-serialized op payload inside the safe DOM runner IIFE."""
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
    return f"({_DOM_OP_RUNNER_JS})({encoded})"


@dataclass
class BatchResult:
    """Structured result + honest raw telemetry for a single-socket batch run."""

    ok: bool
    status: str
    completed_steps: int
    total_steps: int
    steps: list[dict[str, Any]] = field(default_factory=list)
    extracted: dict[str, Any] = field(default_factory=dict)
    human_gate_detected: bool = False
    safety_decision: dict[str, Any] | None = None
    error: str | None = None
    delta_snapshot: dict[str, Any] | None = None
    telemetry: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": self.ok,
            "status": self.status,
            "completed_steps": self.completed_steps,
            "total_steps": self.total_steps,
            "steps": self.steps,
            "extracted": self.extracted,
            "human_gate_detected": self.human_gate_detected,
            "telemetry": self.telemetry,
        }
        if self.safety_decision is not None:
            out["safety_decision"] = self.safety_decision
        if self.error is not None:
            out["error"] = self.error
        if self.delta_snapshot is not None:
            out["delta_snapshot"] = self.delta_snapshot
        return out


class BatchExecutor:
    """Executes declarative browser steps over one persistent CDP WebSocket."""

    def __init__(
        self,
        *,
        policy: SafetyPolicy | None = None,
        tracker: DeltaSnapshotTracker | None = None,
    ) -> None:
        self.policy = policy or SafetyPolicy()
        self.tracker = tracker or DeltaSnapshotTracker()

    async def _probe_and_check_page(self, session: CDPSession) -> SafetyDecision:
        raw = await session.evaluate(HUMAN_GATE_PROBE_JS)
        if not isinstance(raw, dict):
            return SafetyDecision(
                allowed=True, code="ok", reason="Page probe returned no metadata."
            )
        return self.policy.check_page(
            url=str(raw.get("url", "")),
            title=str(raw.get("title", "")),
            text=str(raw.get("text", "")),
            selectors=raw.get("selectors") if isinstance(raw.get("selectors"), list) else (),
            iframe_srcs=raw.get("iframe_srcs") if isinstance(raw.get("iframe_srcs"), list) else (),
        )

    def _build_telemetry(
        self,
        started: float,
        completed_steps: int,
        rt_start: int,
        sent_start: int,
        recv_start: int,
        session: CDPSession,
    ) -> dict[str, Any]:
        elapsed_sec = max(time.perf_counter() - started, 1e-9)
        elapsed_ms = round(elapsed_sec * 1000.0, 3)
        ms_per_step = round(elapsed_ms / completed_steps, 3) if completed_steps > 0 else 0.0
        actions_per_sec = round(completed_steps / elapsed_sec, 2) if completed_steps > 0 else 0.0
        return {
            "elapsed_ms": elapsed_ms,
            "ms_per_step": ms_per_step,
            "actions_per_sec": actions_per_sec,
            "round_trips": max(0, session.round_trips - rt_start),
            "bytes_sent": max(0, session.bytes_sent - sent_start),
            "bytes_received": max(0, session.bytes_received - recv_start),
        }

    async def execute_batch(
        self,
        session: CDPSession,
        steps: Sequence[dict[str, Any]],
        *,
        allow_submit: bool | None = None,
        stop_on_error: bool = True,
        include_delta: bool = False,
        tab_id: str | None = None,
        probe_initial_page: bool = True,
    ) -> BatchResult:
        """Execute declarative steps sequentially over a single persistent CDP session."""
        effective_allow_submit = (
            self.policy.default_allow_submit if allow_submit is None else bool(allow_submit)
        )
        total = len(steps)
        if not session.connected:
            await session.connect()

        started = time.perf_counter()
        rt_start = session.round_trips
        sent_start = session.bytes_sent
        recv_start = session.bytes_received

        step_results: list[dict[str, Any]] = []
        extracted: dict[str, Any] = {}
        completed = 0

        if probe_initial_page and total > 0:
            initial_decision = await self._probe_and_check_page(session)
            if not initial_decision.allowed:
                return BatchResult(
                    ok=False,
                    status="human_gate" if initial_decision.human_gate_detected else "blocked",
                    completed_steps=0,
                    total_steps=total,
                    human_gate_detected=initial_decision.human_gate_detected,
                    safety_decision=initial_decision.to_dict(),
                    error=initial_decision.reason,
                    telemetry=self._build_telemetry(
                        started, 0, rt_start, sent_start, recv_start, session
                    ),
                )

        for idx, raw_step in enumerate(steps):
            if not isinstance(raw_step, dict):
                err_msg = f"Step {idx} must be a JSON object"
                step_results.append({"index": idx, "ok": False, "error": err_msg})
                if stop_on_error:
                    return BatchResult(
                        ok=False,
                        status="error",
                        completed_steps=completed,
                        total_steps=total,
                        steps=step_results,
                        extracted=extracted,
                        error=err_msg,
                        telemetry=self._build_telemetry(
                            started, completed, rt_start, sent_start, recv_start, session
                        ),
                    )
                continue

            op = str(raw_step.get("op", "")).strip().lower()
            if op not in SUPPORTED_OPS:
                err_msg = f"Step {idx}: unsupported op {op!r}"
                step_results.append({"index": idx, "op": op, "ok": False, "error": err_msg})
                if stop_on_error:
                    return BatchResult(
                        ok=False,
                        status="error",
                        completed_steps=completed,
                        total_steps=total,
                        steps=step_results,
                        extracted=extracted,
                        error=err_msg,
                        telemetry=self._build_telemetry(
                            started, completed, rt_start, sent_start, recv_start, session
                        ),
                    )
                continue

            try:
                outcome = await self._run_single_step(
                    session, idx, op, raw_step, allow_submit=effective_allow_submit
                )
            except (CDPError, ValueError, TimeoutError) as exc:
                err_msg = f"Step {idx} ({op}) failed: {exc}"
                step_results.append({"index": idx, "op": op, "ok": False, "error": err_msg})
                if stop_on_error:
                    return BatchResult(
                        ok=False,
                        status="error",
                        completed_steps=completed,
                        total_steps=total,
                        steps=step_results,
                        extracted=extracted,
                        error=err_msg,
                        telemetry=self._build_telemetry(
                            started, completed, rt_start, sent_start, recv_start, session
                        ),
                    )
                continue

            if outcome.get("safety_decision") is not None:
                decision = outcome["safety_decision"]
                step_results.append(
                    {
                        "index": idx,
                        "op": op,
                        "ok": False,
                        "blocked": True,
                        "safety_decision": decision,
                    }
                )
                return BatchResult(
                    ok=False,
                    status="human_gate" if decision.get("human_gate_detected") else "blocked",
                    completed_steps=completed,
                    total_steps=total,
                    steps=step_results,
                    extracted=extracted,
                    human_gate_detected=bool(decision.get("human_gate_detected")),
                    safety_decision=decision,
                    error=str(decision.get("reason", "Blocked by safety policy")),
                    telemetry=self._build_telemetry(
                        started, completed, rt_start, sent_start, recv_start, session
                    ),
                )

            if not outcome.get("ok", False):
                err_msg = str(outcome.get("error", f"Step {idx} ({op}) failed"))
                step_results.append({"index": idx, "op": op, "ok": False, "error": err_msg})
                if stop_on_error:
                    return BatchResult(
                        ok=False,
                        status="error",
                        completed_steps=completed,
                        total_steps=total,
                        steps=step_results,
                        extracted=extracted,
                        error=err_msg,
                        telemetry=self._build_telemetry(
                            started, completed, rt_start, sent_start, recv_start, session
                        ),
                    )
                continue

            completed += 1
            if op == "extract":
                save_key = str(raw_step.get("save_as") or raw_step.get("selector") or f"step_{idx}")
                extracted[save_key] = outcome.get("value", "")
            step_results.append({"index": idx, "op": op, "ok": True, **outcome.get("details", {})})

        delta_dict: dict[str, Any] | None = None
        if include_delta:
            effective_tab_id = tab_id or session.target_id or "default"
            delta: DeltaSnapshot = await capture_snapshot(
                session,
                effective_tab_id,
                self.tracker,
                only_changed=True,
            )
            delta_dict = delta.to_dict()

        return BatchResult(
            ok=True,
            status="ok",
            completed_steps=completed,
            total_steps=total,
            steps=step_results,
            extracted=extracted,
            human_gate_detected=False,
            delta_snapshot=delta_dict,
            telemetry=self._build_telemetry(
                started, completed, rt_start, sent_start, recv_start, session
            ),
        )

    async def _run_single_step(
        self,
        session: CDPSession,
        idx: int,
        op: str,
        step: dict[str, Any],
        *,
        allow_submit: bool,
    ) -> dict[str, Any]:
        if op == "sleep":
            raw_ms = step.get("ms", 0)
            if not isinstance(raw_ms, (int, float)) or raw_ms < 0:
                raise ValueError("sleep requires non-negative numeric 'ms'")
            ms = min(float(raw_ms), float(MAX_SLEEP_MS))
            await asyncio.sleep(ms / 1000.0)
            return {"ok": True, "details": {"slept_ms": ms}}

        if op == "navigate":
            url = str(step.get("url", "")).strip()
            if not url:
                raise ValueError("navigate requires a non-empty 'url'")
            pre_decision = self.policy.check_page(url=url)
            if not pre_decision.allowed:
                return {"ok": False, "safety_decision": pre_decision.to_dict()}
            nav_res = await session.navigate(url)
            post_decision = await self._probe_and_check_page(session)
            if not post_decision.allowed:
                return {"ok": False, "safety_decision": post_decision.to_dict()}
            return {"ok": True, "details": {"url": url, "frame_id": nav_res.get("frameId", "")}}

        if op == "type":
            text = str(step.get("text", ""))
            selector = str(step.get("selector", "")).strip()
            if selector:
                focus_res = await session.evaluate(
                    build_dom_op_expression({"op": "focus_probe", "selector": selector})
                )
                gate = self._check_inline_gate(focus_res)
                if gate is not None:
                    return {"ok": False, "safety_decision": gate.to_dict()}
                if not isinstance(focus_res, dict) or not focus_res.get("ok"):
                    return {
                        "ok": False,
                        "error": str(
                            focus_res.get("error", f"Failed to focus {selector}")
                            if isinstance(focus_res, dict)
                            else f"Failed to focus {selector}"
                        ),
                    }
            await session.insert_text(text)
            return {"ok": True, "details": {"typed_chars": len(text)}}

        if op == "key":
            key_name = str(step.get("key", "")).strip()
            if not key_name:
                raise ValueError("key requires a non-empty 'key'")
            selector = str(step.get("selector", "")).strip()
            in_form = bool(step.get("in_form", False))
            if selector or key_name.lower() in ("enter", "return"):
                probe = await session.evaluate(
                    build_dom_op_expression({"op": "focus_probe", "selector": selector})
                )
                gate = self._check_inline_gate(probe)
                if gate is not None:
                    return {"ok": False, "safety_decision": gate.to_dict()}
                if isinstance(probe, dict):
                    if not probe.get("ok") and selector:
                        return {"ok": False, "error": str(probe.get("error", "Focus failed"))}
                    in_form = in_form or bool(probe.get("in_form", False))
            submit_decision = self.policy.submit_guard.check_action(
                "key",
                selector=selector,
                key=key_name,
                in_form=in_form,
                allow_submit=allow_submit,
            )
            if not submit_decision.allowed:
                return {"ok": False, "safety_decision": submit_decision.to_dict()}
            await session.press_key(key_name)
            return {"ok": True, "details": {"key": key_name}}

        if op in ("click", "dblclick"):
            selector = str(step.get("selector", "")).strip()
            if not selector and "x" in step and "y" in step:
                await session.click_point(
                    float(step["x"]),
                    float(step["y"]),
                    click_count=2 if op == "dblclick" else 1,
                )
                return {"ok": True, "details": {"x": step["x"], "y": step["y"]}}
            if not selector:
                raise ValueError(f"{op} requires 'selector' or ('x', 'y')")

            static_decision = self.policy.submit_guard.check_action(
                op,
                selector=selector,
                label=str(step.get("label", "")),
                allow_submit=allow_submit,
            )
            if not static_decision.allowed:
                return {"ok": False, "safety_decision": static_decision.to_dict()}

            dom_payload = {
                "op": op,
                "selector": selector,
                "allow_submit": allow_submit,
                "sensitive_keywords": list(DEFAULT_SENSITIVE_ACTION_KEYWORDS),
            }
            dom_res = await session.evaluate(build_dom_op_expression(dom_payload))
            gate = self._check_inline_gate(dom_res)
            if gate is not None:
                return {"ok": False, "safety_decision": gate.to_dict()}
            if isinstance(dom_res, dict) and dom_res.get("submit_intercepted"):
                decision = self.policy.submit_guard.check_action(
                    op,
                    selector=selector,
                    label=str(dom_res.get("label", "")),
                    element_type=str(dom_res.get("element_type", "")),
                    tag=str(dom_res.get("tag", "")),
                    in_form=bool(dom_res.get("in_form", False)),
                    allow_submit=allow_submit,
                )
                return {"ok": False, "safety_decision": decision.to_dict()}
            if not isinstance(dom_res, dict) or not dom_res.get("ok"):
                return {
                    "ok": False,
                    "error": str(
                        dom_res.get("error", f"{op} failed on {selector}")
                        if isinstance(dom_res, dict)
                        else f"{op} failed on {selector}"
                    ),
                }
            return {"ok": True, "details": {"selector": selector}}

        if op == "wait_selector":
            selector = str(step.get("selector", "")).strip()
            if not selector:
                raise ValueError("wait_selector requires 'selector'")
            timeout_ms = min(max(int(step.get("timeout_ms", 5000)), 50), MAX_WAIT_TIMEOUT_MS)
            dom_res = await session.evaluate(
                build_dom_op_expression(
                    {
                        "op": "wait_selector",
                        "selector": selector,
                        "timeout_ms": timeout_ms,
                        "visible": bool(step.get("visible", False)),
                    }
                ),
                timeout=(timeout_ms / 1000.0) + 5.0,
            )
            gate = self._check_inline_gate(dom_res)
            if gate is not None:
                return {"ok": False, "safety_decision": gate.to_dict()}
            if not isinstance(dom_res, dict) or not dom_res.get("ok"):
                return {
                    "ok": False,
                    "error": str(
                        dom_res.get("error", f"wait_selector failed: {selector}")
                        if isinstance(dom_res, dict)
                        else f"wait_selector failed: {selector}"
                    ),
                }
            return {"ok": True, "details": {"selector": selector}}

        if op == "fill":
            selector = str(step.get("selector", "")).strip()
            if not selector:
                raise ValueError("fill requires 'selector'")
            value = str(step.get("value", ""))
            dom_res = await session.evaluate(
                build_dom_op_expression({"op": "fill", "selector": selector, "value": value})
            )
            return self._finalize_dom_result(dom_res, f"fill on {selector}", {"selector": selector})

        if op in ("check", "uncheck"):
            selector = str(step.get("selector", "")).strip()
            if not selector:
                raise ValueError(f"{op} requires 'selector'")
            dom_res = await session.evaluate(
                build_dom_op_expression({"op": op, "selector": selector})
            )
            return self._finalize_dom_result(dom_res, f"{op} on {selector}", {"selector": selector})

        if op == "select_option":
            selector = str(step.get("selector", "")).strip()
            if not selector:
                raise ValueError("select_option requires 'selector'")
            if "value" not in step and "label" not in step:
                raise ValueError("select_option requires 'value' or 'label'")
            payload: dict[str, Any] = {"op": "select_option", "selector": selector}
            if "value" in step:
                payload["value"] = step["value"]
            if "label" in step:
                payload["label"] = step["label"]
            dom_res = await session.evaluate(build_dom_op_expression(payload))
            return self._finalize_dom_result(
                dom_res, f"select_option on {selector}", {"selector": selector}
            )

        if op == "scroll":
            payload = {"op": "scroll"}
            for field_name in ("selector", "x", "y", "delta_x", "delta_y"):
                if field_name in step:
                    payload[field_name] = step[field_name]
            dom_res = await session.evaluate(build_dom_op_expression(payload))
            return self._finalize_dom_result(dom_res, "scroll", {})

        if op == "extract":
            selector = str(step.get("selector", "")).strip()
            if not selector:
                raise ValueError("extract requires 'selector'")
            attribute = str(step.get("attribute", "text"))
            dom_res = await session.evaluate(
                build_dom_op_expression(
                    {"op": "extract", "selector": selector, "attribute": attribute}
                )
            )
            gate = self._check_inline_gate(dom_res)
            if gate is not None:
                return {"ok": False, "safety_decision": gate.to_dict()}
            if not isinstance(dom_res, dict) or not dom_res.get("ok"):
                return {
                    "ok": False,
                    "error": str(
                        dom_res.get("error", f"extract failed: {selector}")
                        if isinstance(dom_res, dict)
                        else f"extract failed: {selector}"
                    ),
                }
            return {
                "ok": True,
                "value": dom_res.get("value", ""),
                "details": {"selector": selector, "attribute": attribute},
            }

        if op == "assert":
            payload = {"op": "assert"}
            for field_name in (
                "selector",
                "exists",
                "text_contains",
                "value_equals",
                "checked",
                "url_contains",
            ):
                if field_name in step:
                    payload[field_name] = step[field_name]
            dom_res = await session.evaluate(build_dom_op_expression(payload))
            return self._finalize_dom_result(dom_res, f"assert at step {idx}", {})

        raise ValueError(f"Unhandled op: {op}")

    def _check_inline_gate(self, dom_res: Any) -> SafetyDecision | None:
        if isinstance(dom_res, dict) and dom_res.get("human_gate_hits"):
            hits = dom_res["human_gate_hits"]
            return self.policy.human_gate.inspect(
                url=str(dom_res.get("url", "")),
                title=str(dom_res.get("title", "")),
                selectors=hits if isinstance(hits, list) else (),
            )
        return None

    def _finalize_dom_result(
        self,
        dom_res: Any,
        context: str,
        details: dict[str, Any],
    ) -> dict[str, Any]:
        gate = self._check_inline_gate(dom_res)
        if gate is not None:
            return {"ok": False, "safety_decision": gate.to_dict()}
        if not isinstance(dom_res, dict) or not dom_res.get("ok"):
            err = (
                str(dom_res.get("error", f"{context} failed"))
                if isinstance(dom_res, dict)
                else f"{context} failed"
            )
            return {"ok": False, "error": err}
        return {"ok": True, "details": details}
