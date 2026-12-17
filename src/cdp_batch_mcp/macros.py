"""Parameterized JSON macro store with safe ``{{param}}`` substitution.

Stores macros as plain JSON files under ``CDP_BATCH_STATE_DIR`` (or
``~/.cdp-batch-mcp``). Never uses ``eval`` or ``exec``; missing parameters
raise a clear ``ValueError``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cdp_batch_mcp.batch import SUPPORTED_OPS, BatchExecutor, BatchResult
from cdp_batch_mcp.cdp import CDPSession

MACRO_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
EXACT_PLACEHOLDER_RE = re.compile(r"^\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}$")


def resolve_state_dir(state_dir: str | Path | None = None) -> Path:
    """Resolve persistence directory from argument, ``CDP_BATCH_STATE_DIR``, or home."""
    if state_dir is not None:
        return Path(state_dir).expanduser()
    env_val = os.environ.get("CDP_BATCH_STATE_DIR", "").strip()
    if env_val:
        return Path(env_val).expanduser()
    return Path.home() / ".cdp-batch-mcp"


def validate_macro_name(name: str) -> str:
    """Validate macro slug to prevent path traversal or invalid filenames."""
    cleaned = (name or "").strip()
    if not MACRO_NAME_RE.match(cleaned) or ".." in cleaned:
        raise ValueError(
            f"Invalid macro name {name!r}: use 1-64 characters matching [a-zA-Z0-9._-], "
            "starting with an alphanumeric character and containing no '..'."
        )
    return cleaned


def extract_placeholders(value: Any) -> set[str]:
    """Collect all ``{{param}}`` placeholder names referenced in ``value``."""
    found: set[str] = set()
    if isinstance(value, str):
        found.update(PLACEHOLDER_RE.findall(value))
    elif isinstance(value, list):
        for item in value:
            found.update(extract_placeholders(item))
    elif isinstance(value, dict):
        for item in value.values():
            found.update(extract_placeholders(item))
    return found


def substitute_placeholders(value: Any, params: Mapping[str, Any]) -> Any:
    """Recursively substitute ``{{param}}`` tokens without eval/exec."""
    missing: set[str] = set()

    def _walk(node: Any) -> Any:
        if isinstance(node, str):
            exact = EXACT_PLACEHOLDER_RE.match(node)
            if exact:
                key = exact.group(1)
                if key not in params or params[key] is None:
                    missing.add(key)
                    return node
                return params[key]

            def _replace(match: re.Match[str]) -> str:
                key = match.group(1)
                if key not in params or params[key] is None:
                    missing.add(key)
                    return match.group(0)
                return str(params[key])

            return PLACEHOLDER_RE.sub(_replace, node)

        if isinstance(node, list):
            return [_walk(item) for item in node]

        if isinstance(node, dict):
            return {k: _walk(v) for k, v in node.items()}

        return node

    rendered = _walk(value)
    if missing:
        names = ", ".join(sorted(missing))
        raise ValueError(f"Missing required macro parameter(s): {names}")
    return rendered


class MacroStore:
    """File-backed store for reusable, parameterized JSON browser macros."""

    def __init__(self, state_dir: str | Path | None = None) -> None:
        self.state_dir = resolve_state_dir(state_dir)
        self.macros_dir = self.state_dir / "macros"

    def _macro_path(self, name: str) -> Path:
        safe_name = validate_macro_name(name)
        return self.macros_dir / f"{safe_name}.json"

    def save(
        self,
        name: str,
        steps: Sequence[dict[str, Any]],
        *,
        description: str = "",
        defaults: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Validate and persist a macro as a JSON file."""
        safe_name = validate_macro_name(name)
        step_list = list(steps)
        if not step_list:
            raise ValueError("Macro must contain at least one step")

        for idx, step in enumerate(step_list):
            if not isinstance(step, dict):
                raise ValueError(f"Macro step {idx} must be a JSON object")
            op = str(step.get("op", "")).strip().lower()
            if op not in SUPPORTED_OPS:
                raise ValueError(f"Macro step {idx} uses unsupported op: {op!r}")

        placeholders = sorted(extract_placeholders(step_list))
        defaults_dict = dict(defaults) if defaults else {}
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        record: dict[str, Any] = {
            "name": safe_name,
            "description": str(description or "").strip(),
            "params": placeholders,
            "defaults": defaults_dict,
            "steps": step_list,
            "updated_at": now_iso,
        }

        self.macros_dir.mkdir(parents=True, exist_ok=True)
        path = self._macro_path(safe_name)
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        tmp_path.replace(path)
        return record

    def get(self, name: str) -> dict[str, Any]:
        """Load a single macro definition by name."""
        path = self._macro_path(name)
        if not path.is_file():
            raise KeyError(f"Macro not found: {name!r}")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Corrupt macro file for {name!r}")
        return data

    def list(self) -> list[dict[str, Any]]:
        """List metadata for all saved macros sorted by name."""
        if not self.macros_dir.is_dir():
            return []
        entries: list[dict[str, Any]] = []
        for path in sorted(self.macros_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            steps = data.get("steps")
            entries.append(
                {
                    "name": str(data.get("name", path.stem)),
                    "description": str(data.get("description", "")),
                    "params": list(data.get("params", [])),
                    "defaults": dict(data.get("defaults", {})),
                    "step_count": len(steps) if isinstance(steps, list) else 0,
                    "updated_at": str(data.get("updated_at", "")),
                }
            )
        return entries

    def delete(self, name: str) -> bool:
        """Delete a persisted macro. Returns True if removed, False if missing."""
        path = self._macro_path(name)
        if not path.is_file():
            return False
        path.unlink()
        return True

    def render(
        self,
        name: str,
        params: Mapping[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Render a macro's steps by applying defaults + caller ``params``."""
        record = self.get(name)
        merged: dict[str, Any] = {}
        stored_defaults = record.get("defaults")
        if isinstance(stored_defaults, dict):
            merged.update(stored_defaults)
        if params:
            merged.update(params)
        steps = record.get("steps")
        if not isinstance(steps, list):
            raise ValueError(f"Macro {name!r} has invalid steps definition")
        rendered = substitute_placeholders(steps, merged)
        if not isinstance(rendered, list):
            raise ValueError(f"Macro {name!r} did not render to a list of steps")
        return rendered

    async def run(
        self,
        name: str,
        executor: BatchExecutor,
        session: CDPSession,
        *,
        params: Mapping[str, Any] | None = None,
        allow_submit: bool | None = None,
        include_delta: bool = False,
        tab_id: str | None = None,
        probe_initial_page: bool = True,
    ) -> BatchResult:
        """Render a macro and execute its steps via ``BatchExecutor``."""
        rendered_steps = self.render(name, params=params)
        return await executor.execute_batch(
            session,
            rendered_steps,
            allow_submit=allow_submit,
            include_delta=include_delta,
            tab_id=tab_id,
            probe_initial_page=probe_initial_page,
        )
