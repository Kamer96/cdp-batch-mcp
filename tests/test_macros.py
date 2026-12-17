"""Tests for MacroStore persistence, safe {{param}} substitution, and execution."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from cdp_batch_mcp.batch import BatchExecutor
from cdp_batch_mcp.benchmark import MockCDPPage, create_loopback_cdp_server
from cdp_batch_mcp.cdp import CDPSession
from cdp_batch_mcp.macros import MacroStore, resolve_state_dir


def test_macro_crud_and_safe_substitution(tmp_path: Path) -> None:
    store = MacroStore(state_dir=tmp_path)
    assert store.list() == []

    saved = store.save(
        "fill-profile",
        [
            {"op": "fill", "selector": "#full-name", "value": "{{name}}"},
            {"op": "fill", "selector": "#work-email", "value": "{{user}}@{{domain}}"},
            {"op": "sleep", "ms": "{{delay_ms}}"},
        ],
        description="Fill basic user profile",
        defaults={"domain": "example.test", "delay_ms": 10},
    )
    assert saved["params"] == ["delay_ms", "domain", "name", "user"]

    listed = store.list()
    assert len(listed) == 1
    assert listed[0]["name"] == "fill-profile"
    assert listed[0]["step_count"] == 3

    rendered = store.render("fill-profile", params={"name": "Ada", "user": "ada"})
    assert rendered == [
        {"op": "fill", "selector": "#full-name", "value": "Ada"},
        {"op": "fill", "selector": "#work-email", "value": "ada@example.test"},
        {"op": "sleep", "ms": 10},
    ]

    # Missing required parameter raises clean ValueError
    with pytest.raises(ValueError, match="Missing required macro parameter.*name"):
        store.render("fill-profile", params={"user": "ada"})

    assert store.delete("fill-profile") is True
    assert store.delete("fill-profile") is False


def test_macro_validation_prevents_path_traversal_and_invalid_ops(tmp_path: Path) -> None:
    store = MacroStore(state_dir=tmp_path)

    for bad_name in ("", "../escape", "dir/name", "a\\b", ".hidden"):
        with pytest.raises(ValueError, match="Invalid macro name"):
            store.save(bad_name, [{"op": "sleep", "ms": 1}])

    with pytest.raises(ValueError, match="unsupported op"):
        store.save("bad-op", [{"op": "shell_exec", "cmd": "whoami"}])


def test_resolve_state_dir_reads_env_var(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CDP_BATCH_STATE_DIR", str(tmp_path / "custom-state"))
    assert resolve_state_dir() == tmp_path / "custom-state"


def test_macro_run_end_to_end_against_loopback_cdp(tmp_path: Path) -> None:
    async def run() -> None:
        store = MacroStore(state_dir=tmp_path)
        store.save(
            "preview-user",
            [
                {"op": "fill", "selector": "#full-name", "value": "{{full_name}}"},
                {"op": "select_option", "selector": "#region-select", "value": "{{region}}"},
                {"op": "click", "selector": "#btn-preview"},
                {"op": "extract", "selector": "#preview-summary", "save_as": "summary"},
            ],
            defaults={"region": "eu-west"},
        )

        page = MockCDPPage()
        executor = BatchExecutor()
        async with (
            create_loopback_cdp_server(page) as srv,
            CDPSession(host=srv.host, port=srv.port) as session,
        ):
            res = await store.run(
                "preview-user",
                executor,
                session,
                params={"full_name": "Alan Turing"},
            )
            assert res.ok is True
            assert res.extracted["summary"] == "Alan Turing | eu-west | community"

    asyncio.run(run())
