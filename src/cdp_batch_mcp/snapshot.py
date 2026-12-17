"""Zero-screenshot semantic element finder and Compact Delta Snapshot Engine.

Extracts compact interactive element metadata from the DOM without transferring
base64 screenshots, redacts password fields in-browser before serialization,
and computes per-tab incremental diffs (``added`` / ``changed`` / ``removed``)
when ``only_changed=True``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from cdp_batch_mcp.cdp import CDPSession

DIFF_FIELDS: tuple[str, ...] = (
    "tag",
    "role",
    "name",
    "text",
    "selector",
    "value",
    "input_type",
    "checked",
    "disabled",
    "visible",
    "href",
)


@dataclass(frozen=True)
class ElementNode:
    """Compact semantic representation of an interactive DOM element."""

    key: str
    tag: str
    selector: str
    role: str = ""
    name: str = ""
    text: str = ""
    value: str = ""
    input_type: str = ""
    checked: bool | None = None
    disabled: bool = False
    visible: bool = True
    rect: dict[str, int] = field(default_factory=dict)
    href: str = ""

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> ElementNode:
        input_type = str(raw.get("input_type", "")).lower()
        value = str(raw.get("value", ""))
        if input_type == "password" and value:
            value = "[REDACTED]"
        raw_rect = raw.get("rect")
        rect: dict[str, int] = {}
        if isinstance(raw_rect, dict):
            for axis in ("x", "y", "w", "h"):
                if axis in raw_rect and isinstance(raw_rect[axis], (int, float)):
                    rect[axis] = int(round(raw_rect[axis]))
        checked_raw = raw.get("checked")
        checked = bool(checked_raw) if isinstance(checked_raw, bool) else None
        selector = str(raw.get("selector", ""))
        key = str(raw.get("key") or selector or f"{raw.get('tag', 'el')}:0")
        return cls(
            key=key,
            tag=str(raw.get("tag", "")).lower(),
            selector=selector,
            role=str(raw.get("role", "")).lower(),
            name=str(raw.get("name", ""))[:120],
            text=str(raw.get("text", ""))[:120],
            value=value[:200],
            input_type=input_type,
            checked=checked,
            disabled=bool(raw.get("disabled", False)),
            visible=bool(raw.get("visible", True)),
            rect=rect,
            href=str(raw.get("href", ""))[:200],
        )

    def to_compact_dict(self) -> dict[str, Any]:
        """Serialize omitting empty/default fields to keep LLM token usage low."""
        out: dict[str, Any] = {
            "key": self.key,
            "tag": self.tag,
            "selector": self.selector,
        }
        if self.role:
            out["role"] = self.role
        if self.name:
            out["name"] = self.name
        if self.text and self.text != self.name:
            out["text"] = self.text
        if self.value:
            out["value"] = self.value
        if self.input_type:
            out["input_type"] = self.input_type
        if self.checked is not None:
            out["checked"] = self.checked
        if self.disabled:
            out["disabled"] = True
        if not self.visible:
            out["visible"] = False
        if self.rect:
            out["rect"] = self.rect
        if self.href:
            out["href"] = self.href
        return out

    def diff_against(self, previous: ElementNode) -> dict[str, dict[str, Any]]:
        """Return field-level differences from ``previous`` to ``self``."""
        changes: dict[str, dict[str, Any]] = {}
        for attr in DIFF_FIELDS:
            old_val = getattr(previous, attr)
            new_val = getattr(self, attr)
            if old_val != new_val:
                changes[attr] = {"from": old_val, "to": new_val}
        return changes


@dataclass(frozen=True)
class PageSnapshot:
    """Full stored baseline snapshot for a browser tab."""

    tab_id: str
    url: str
    title: str
    revision: int
    elements: tuple[ElementNode, ...]

    def by_key(self) -> dict[str, ElementNode]:
        return {node.key: node for node in self.elements}


@dataclass(frozen=True)
class DeltaSnapshot:
    """Either a full baseline snapshot or a compact per-tab delta diff."""

    tab_id: str
    url: str
    title: str
    revision: int
    is_delta: bool
    total_elements: int
    elements: tuple[ElementNode, ...] = ()
    added: tuple[dict[str, Any], ...] = ()
    changed: tuple[dict[str, Any], ...] = ()
    removed: tuple[str, ...] = ()
    url_changed: bool = False
    title_changed: bool = False

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "tab_id": self.tab_id,
            "url": self.url,
            "title": self.title,
            "revision": self.revision,
            "is_delta": self.is_delta,
            "total_elements": self.total_elements,
        }
        if self.is_delta:
            payload["summary"] = {
                "added": len(self.added),
                "changed": len(self.changed),
                "removed": len(self.removed),
            }
            payload["added"] = list(self.added)
            payload["changed"] = list(self.changed)
            payload["removed"] = list(self.removed)
            if self.url_changed:
                payload["url_changed"] = True
            if self.title_changed:
                payload["title_changed"] = True
        else:
            payload["elements"] = [node.to_compact_dict() for node in self.elements]
        return payload


class DeltaSnapshotTracker:
    """Tracks interactive DOM snapshots per ``tab_id`` and emits compact diffs."""

    def __init__(self) -> None:
        self._last_by_tab: dict[str, PageSnapshot] = {}
        self._revision_by_tab: dict[str, int] = {}

    def record(
        self,
        tab_id: str,
        url: str,
        title: str,
        elements: Sequence[ElementNode],
        *,
        only_changed: bool = False,
    ) -> DeltaSnapshot:
        """Store a new snapshot for ``tab_id`` and return full or delta view."""
        revision = self._revision_by_tab.get(tab_id, 0) + 1
        self._revision_by_tab[tab_id] = revision

        nodes = tuple(elements)
        previous = self._last_by_tab.get(tab_id)
        current = PageSnapshot(
            tab_id=tab_id,
            url=url,
            title=title,
            revision=revision,
            elements=nodes,
        )
        self._last_by_tab[tab_id] = current

        if not only_changed or previous is None:
            return DeltaSnapshot(
                tab_id=tab_id,
                url=url,
                title=title,
                revision=revision,
                is_delta=False,
                total_elements=len(nodes),
                elements=nodes,
            )

        prev_map = previous.by_key()
        curr_map = current.by_key()

        added: list[dict[str, Any]] = []
        changed: list[dict[str, Any]] = []
        removed: list[str] = []

        for key, node in curr_map.items():
            old_node = prev_map.get(key)
            if old_node is None:
                added.append(node.to_compact_dict())
            else:
                field_diff = node.diff_against(old_node)
                if field_diff:
                    changed.append(
                        {
                            "key": key,
                            "selector": node.selector,
                            "changes": field_diff,
                        }
                    )

        for key in prev_map:
            if key not in curr_map:
                removed.append(key)

        return DeltaSnapshot(
            tab_id=tab_id,
            url=url,
            title=title,
            revision=revision,
            is_delta=True,
            total_elements=len(nodes),
            added=tuple(added),
            changed=tuple(changed),
            removed=tuple(removed),
            url_changed=(url != previous.url),
            title_changed=(title != previous.title),
        )

    def get_latest(self, tab_id: str) -> PageSnapshot | None:
        return self._last_by_tab.get(tab_id)

    def reset(self, tab_id: str | None = None) -> None:
        if tab_id is None:
            self._last_by_tab.clear()
            self._revision_by_tab.clear()
        else:
            self._last_by_tab.pop(tab_id, None)
            self._revision_by_tab.pop(tab_id, None)

    def tracked_tabs(self) -> list[str]:
        return sorted(self._last_by_tab.keys())


def find_elements(
    elements: Sequence[ElementNode],
    *,
    query: str = "",
    role: str = "",
    tag: str = "",
    text: str = "",
    selector: str = "",
    visible_only: bool = True,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Rank and filter interactive elements without taking any screenshots."""
    norm_query = query.strip().lower()
    norm_role = role.strip().lower()
    norm_tag = tag.strip().lower()
    norm_text = text.strip().lower()
    norm_selector = selector.strip().lower()
    query_tokens = [tok for tok in norm_query.split() if tok]

    scored: list[tuple[int, int, ElementNode]] = []

    for index, node in enumerate(elements):
        if visible_only and not node.visible:
            continue
        if norm_role and node.role != norm_role:
            continue
        if norm_tag and node.tag != norm_tag:
            continue
        if norm_selector and norm_selector not in node.selector.lower():
            continue
        if norm_text:
            hay = f"{node.name} {node.text} {node.value}".lower()
            if norm_text not in hay:
                continue

        score = 0
        if norm_query:
            name_l = node.name.lower()
            text_l = node.text.lower()
            sel_l = node.selector.lower()
            combined = f"{name_l} {text_l} {node.role} {node.tag} {sel_l} {node.value.lower()}"

            if name_l == norm_query or text_l == norm_query:
                score += 100
            elif name_l.startswith(norm_query) or text_l.startswith(norm_query):
                score += 75
            elif norm_query in name_l or norm_query in text_l:
                score += 55
            elif norm_query in sel_l:
                score += 40
            else:
                token_hits = sum(1 for tok in query_tokens if tok in combined)
                if token_hits == 0:
                    continue
                score += token_hits * 20
        else:
            score = 10

        if node.visible:
            score += 5
        if not node.disabled:
            score += 2
        scored.append((score, -index, node))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    results: list[dict[str, Any]] = []
    for score, _neg_idx, node in scored[: max(1, int(limit))]:
        entry = node.to_compact_dict()
        entry["score"] = score
        results.append(entry)
    return results


def build_snapshot_js(max_elements: int = 200) -> str:
    """Build the read-only in-browser DOM semantic snapshot script."""
    capped = max(1, min(int(max_elements), 1000))
    return (
        f"(() => {{\n"
        f"  const MAX_ELEMENTS = {capped};\n"
        r"""  const INTERACTIVE_QUERY = [
    'a[href]',
    'button',
    'input',
    'select',
    'textarea',
    '[role="button"]',
    '[role="link"]',
    '[role="textbox"]',
    '[role="checkbox"]',
    '[role="radio"]',
    '[role="combobox"]',
    '[role="tab"]',
    '[role="menuitem"]',
    '[tabindex]:not([tabindex="-1"])'
  ].join(',');

  const cssEscape = (val) => {
    if (window.CSS && typeof window.CSS.escape === 'function') {
      return window.CSS.escape(val);
    }
    return String(val).replace(/[^a-zA-Z0-9_-]/g, '\\$&');
  };

  const buildSelector = (el) => {
    const tag = el.tagName.toLowerCase();
    if (el.id) {
      return '#' + cssEscape(el.id);
    }
    const testId = el.getAttribute('data-testid');
    if (testId) {
      return `[data-testid="${cssEscape(testId)}"]`;
    }
    const nameAttr = el.getAttribute('name');
    if (nameAttr) {
      return `${tag}[name="${cssEscape(nameAttr)}"]`;
    }
    const parts = [];
    let cur = el;
    let depth = 0;
    while (cur && cur.nodeType === 1 && depth < 4) {
      const cTag = cur.tagName.toLowerCase();
      if (cur.id) {
        parts.unshift('#' + cssEscape(cur.id));
        break;
      }
      let nth = 1;
      let sib = cur.previousElementSibling;
      while (sib) {
        if (sib.tagName === cur.tagName) nth += 1;
        sib = sib.previousElementSibling;
      }
      parts.unshift(`${cTag}:nth-of-type(${nth})`);
      cur = cur.parentElement;
      depth += 1;
    }
    return parts.join(' > ');
  };

  const inferRole = (el) => {
    const explicit = (el.getAttribute('role') || '').trim().toLowerCase();
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return 'link';
    if (tag === 'button') return 'button';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const t = (el.getAttribute('type') || 'text').toLowerCase();
      if (t === 'checkbox') return 'checkbox';
      if (t === 'radio') return 'radio';
      if (t === 'submit' || t === 'button' || t === 'reset') return 'button';
      return 'textbox';
    }
    return '';
  };

  const getAccessibleName = (el) => {
    const aria = el.getAttribute('aria-label');
    if (aria) return aria.trim();
    if (el.id) {
      const lbl = document.querySelector(`label[for="${cssEscape(el.id)}"]`);
      if (lbl && lbl.innerText) return lbl.innerText.trim();
    }
    const placeholder = el.getAttribute('placeholder');
    if (placeholder) return placeholder.trim();
    const title = el.getAttribute('title');
    if (title) return title.trim();
    const text = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    if (text) return text.slice(0, 120);
    return (el.getAttribute('name') || '').trim();
  };

  const seen = new Set();
  const nodes = Array.from(document.querySelectorAll(INTERACTIVE_QUERY));
  const elements = [];

  for (const el of nodes) {
    if (elements.length >= MAX_ELEMENTS) break;
    if (seen.has(el)) continue;
    seen.add(el);

    const style = window.getComputedStyle ? window.getComputedStyle(el) : null;
    const rect = el.getBoundingClientRect
      ? el.getBoundingClientRect()
      : { x: 0, y: 0, width: 0, height: 0 };
    const shown = !style || (
      style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0'
    );
    const visible = Boolean(shown && (rect.width > 0 || rect.height > 0));

    const tag = el.tagName.toLowerCase();
    const inputType = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
    let value = '';
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      if (inputType === 'password') {
        value = el.value ? '[REDACTED]' : '';
      } else {
        value = String(el.value || '').slice(0, 200);
      }
    }
    const isCheckable = inputType === 'checkbox' || inputType === 'radio';
    const checked = isCheckable ? Boolean(el.checked) : null;
    const selector = buildSelector(el);
    const text = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120);

    elements.push({
      key: selector,
      tag,
      role: inferRole(el),
      name: getAccessibleName(el).slice(0, 120),
      text,
      selector,
      value,
      input_type: inputType,
      checked,
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      visible,
      rect: {
        x: Math.round(rect.x || 0),
        y: Math.round(rect.y || 0),
        w: Math.round(rect.width || 0),
        h: Math.round(rect.height || 0)
      },
      href: tag === 'a' ? String(el.getAttribute('href') || '').slice(0, 200) : ''
    });
  }

  return {
    url: String(window.location && window.location.href || ''),
    title: String(document.title || ''),
    elements
  };
})()"""
    )


async def capture_snapshot(
    session: CDPSession,
    tab_id: str,
    tracker: DeltaSnapshotTracker,
    *,
    only_changed: bool = False,
    max_elements: int = 200,
) -> DeltaSnapshot:
    """Evaluate the semantic snapshot script over CDP and record full/delta diff."""
    raw = await session.evaluate(build_snapshot_js(max_elements=max_elements))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected snapshot dict from CDP, got {type(raw).__name__}")
    url = str(raw.get("url", ""))
    title = str(raw.get("title", ""))
    raw_elements = raw.get("elements")
    nodes = [
        ElementNode.from_raw(item)
        for item in (raw_elements if isinstance(raw_elements, list) else [])
        if isinstance(item, dict)
    ]
    return tracker.record(tab_id, url, title, nodes, only_changed=only_changed)


def estimate_tokens(payload: Any) -> int:
    """Roughly estimate token count as serialized UTF-8 byte length / 4."""
    if isinstance(payload, bytes):
        byte_len = len(payload)
    elif isinstance(payload, str):
        byte_len = len(payload.encode("utf-8"))
    else:
        byte_len = len(
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        )
    return max(1, (byte_len + 3) // 4) if byte_len > 0 else 0
