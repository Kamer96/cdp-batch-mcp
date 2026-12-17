"""End-to-end tests for CDPSession and BatchExecutor against a loopback CDP server."""

from __future__ import annotations

import asyncio

import pytest

from cdp_batch_mcp.batch import SUPPORTED_OPS, BatchExecutor
from cdp_batch_mcp.benchmark import MockCDPPage, create_loopback_cdp_server
from cdp_batch_mcp.cdp import (
    CDPSession,
    async_get_browser_version,
    async_list_targets,
    list_targets,
)
from cdp_batch_mcp.snapshot import DeltaSnapshotTracker, capture_snapshot


def test_cdp_discovery_rejects_remote_host_by_default() -> None:
    with pytest.raises(ValueError, match="non-loopback"):
        list_targets(host="10.0.0.5", port=9222)


def test_cdp_http_discovery_and_target_attach() -> None:
    async def run() -> None:
        page = MockCDPPage()
        async with create_loopback_cdp_server(page) as srv:
            ver = await async_get_browser_version(srv.host, srv.port)
            assert "CDPBatchMockChrome" in ver["Browser"]

            targets = await async_list_targets(srv.host, srv.port)
            assert len(targets) == 1
            assert targets[0].id == "tab-1"

            async with CDPSession(host=srv.host, port=srv.port) as session:
                sid = await session.attach_to_target("tab-1")
                assert sid == "session-tab-1"
                assert session.session_id == "session-tab-1"
                assert session.round_trips == 1

    asyncio.run(run())


def test_batch_executor_runs_all_14_ops_with_telemetry_and_delta() -> None:
    assert len(SUPPORTED_OPS) == 14

    async def run() -> None:
        page = MockCDPPage()
        tracker = DeltaSnapshotTracker()
        executor = BatchExecutor(tracker=tracker)

        steps = [
            {"op": "navigate", "url": "https://sandbox.example.test/workspace/settings?mode=test"},
            {"op": "wait_selector", "selector": "#full-name", "timeout_ms": 500},
            {"op": "fill", "selector": "#full-name", "value": "Grace Hopper 🚀"},
            {"op": "type", "selector": "#notes-area", "text": "UTF-8: café résumé naïve 日本語"},
            {"op": "key", "key": "Tab"},
            {"op": "select_option", "selector": "#region-select", "value": "eu-west"},
            {"op": "select_option", "selector": "#plan-select", "label": "Open Source"},
            {"op": "check", "selector": "#opt-delta-snapshots"},
            {"op": "uncheck", "selector": "#opt-marketing"},
            {"op": "scroll", "selector": "#preview-card"},
            {"op": "click", "selector": "#btn-preview"},
            {"op": "dblclick", "selector": "#tab-advanced"},
            {"op": "sleep", "ms": 5},
            {"op": "assert", "selector": "#full-name", "value_equals": "Grace Hopper 🚀"},
            {"op": "extract", "selector": "#preview-summary", "save_as": "summary"},
        ]
        assert {s["op"] for s in steps} == SUPPORTED_OPS

        async with (
            create_loopback_cdp_server(page) as srv,
            CDPSession(host=srv.host, port=srv.port) as session,
        ):
            await capture_snapshot(session, "tab-1", tracker, only_changed=False)
            result = await executor.execute_batch(
                session,
                steps,
                include_delta=True,
                tab_id="tab-1",
            )

            assert result.ok is True
            assert result.status == "ok"
            assert result.completed_steps == len(steps)
            assert result.human_gate_detected is False
            assert result.extracted["summary"] == "Grace Hopper 🚀 | eu-west | open-source"
            assert page.elements["#notes-area"].value == "UTF-8: café résumé naïve 日本語"
            assert page.elements["#opt-delta-snapshots"].checked is True
            assert page.elements["#opt-marketing"].checked is False

            # Honest raw telemetry fields present and positive
            assert result.telemetry["elapsed_ms"] > 0
            assert result.telemetry["ms_per_step"] > 0
            assert result.telemetry["actions_per_sec"] > 0
            assert result.telemetry["round_trips"] >= len(steps)

            # Compact delta returned and shows changed fields
            assert result.delta_snapshot is not None
            assert result.delta_snapshot["is_delta"] is True
            changed_keys = {c["key"] for c in result.delta_snapshot["changed"]}
            assert "#full-name" in changed_keys
            assert "#preview-summary" in changed_keys

    asyncio.run(run())


def test_batch_executor_blocks_privacy_url_before_navigation() -> None:
    async def run() -> None:
        page = MockCDPPage()
        executor = BatchExecutor()

        async with (
            create_loopback_cdp_server(page) as srv,
            CDPSession(host=srv.host, port=srv.port) as session,
        ):
            res = await executor.execute_batch(
                session,
                [{"op": "navigate", "url": "https://vault.bitwarden.com/#/vault"}],
            )
            assert res.ok is False
            assert res.status == "blocked"
            assert res.safety_decision is not None
            assert res.safety_decision["category"] == "password_manager"
            # Page URL never changed
            assert "bitwarden" not in page.url

    asyncio.run(run())


def test_batch_executor_halts_immediately_on_human_gate_captcha() -> None:
    async def run() -> None:
        page = MockCDPPage()
        page.captcha_selectors = [".cf-turnstile"]
        executor = BatchExecutor()

        async with (
            create_loopback_cdp_server(page) as srv,
            CDPSession(host=srv.host, port=srv.port) as session,
        ):
            res = await executor.execute_batch(
                session,
                [{"op": "fill", "selector": "#full-name", "value": "Should Not Run"}],
            )
            assert res.ok is False
            assert res.status == "human_gate"
            assert res.human_gate_detected is True
            assert res.completed_steps == 0
            assert page.elements["#full-name"].value == ""

    asyncio.run(run())


def test_batch_executor_submit_guard_blocks_and_approves() -> None:
    async def run() -> None:
        page = MockCDPPage()
        executor = BatchExecutor()

        async with (
            create_loopback_cdp_server(page) as srv,
            CDPSession(host=srv.host, port=srv.port) as session,
        ):
            # Blocked when allow_submit=False
            blocked = await executor.execute_batch(
                session,
                [{"op": "click", "selector": "#btn-save-submit"}],
                allow_submit=False,
            )
            assert blocked.ok is False
            assert blocked.status == "blocked"
            assert blocked.safety_decision is not None
            assert blocked.safety_decision["code"] == "submit_blocked"

            # Destructive delete button blocked too
            blocked_del = await executor.execute_batch(
                session,
                [{"op": "click", "selector": "#btn-delete-workspace"}],
                allow_submit=False,
            )
            assert blocked_del.ok is False
            assert blocked_del.safety_decision is not None
            assert blocked_del.safety_decision["code"] == "submit_blocked"

            # Enter inside form input blocked when allow_submit=False
            blocked_key = await executor.execute_batch(
                session,
                [{"op": "key", "selector": "#full-name", "key": "Enter"}],
                allow_submit=False,
            )
            assert blocked_key.ok is False
            assert blocked_key.safety_decision is not None
            assert blocked_key.safety_decision["code"] == "submit_blocked"

            # Approved when allow_submit=True
            allowed = await executor.execute_batch(
                session,
                [{"op": "click", "selector": "#btn-save-submit"}],
                allow_submit=True,
            )
            assert allowed.ok is True
            assert allowed.completed_steps == 1

    asyncio.run(run())


def test_batch_executor_rejects_unsupported_op() -> None:
    async def run() -> None:
        page = MockCDPPage()
        executor = BatchExecutor()
        async with (
            create_loopback_cdp_server(page) as srv,
            CDPSession(host=srv.host, port=srv.port) as session,
        ):
            res = await executor.execute_batch(
                session,
                [{"op": "eval_arbitrary_code", "code": "1+1"}],
            )
            assert res.ok is False
            assert res.status == "error"
            assert "unsupported op" in (res.error or "")

    asyncio.run(run())
