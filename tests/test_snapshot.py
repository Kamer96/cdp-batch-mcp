"""Tests for DeltaSnapshotTracker, password redaction, and semantic find_elements."""

from __future__ import annotations

from cdp_batch_mcp.snapshot import DeltaSnapshotTracker, ElementNode, find_elements


def _sample_nodes() -> list[ElementNode]:
    return [
        ElementNode.from_raw(
            {
                "key": "#email",
                "tag": "input",
                "role": "textbox",
                "name": "Work email",
                "selector": "#email",
                "input_type": "email",
                "value": "",
                "visible": True,
            }
        ),
        ElementNode.from_raw(
            {
                "key": "#secret",
                "tag": "input",
                "role": "textbox",
                "name": "Password",
                "selector": "#secret",
                "input_type": "password",
                "value": "super-secret-value",
                "visible": True,
            }
        ),
        ElementNode.from_raw(
            {
                "key": "#save-btn",
                "tag": "button",
                "role": "button",
                "name": "Save settings",
                "text": "Save settings",
                "selector": "#save-btn",
                "visible": True,
            }
        ),
        ElementNode.from_raw(
            {
                "key": "#hidden-link",
                "tag": "a",
                "role": "link",
                "name": "Hidden link",
                "selector": "#hidden-link",
                "visible": False,
            }
        ),
    ]


def test_password_value_is_redacted_in_element_node() -> None:
    nodes = _sample_nodes()
    pw = next(n for n in nodes if n.key == "#secret")
    assert pw.value == "[REDACTED]"
    assert "super-secret-value" not in str(pw.to_compact_dict())


def test_delta_snapshot_tracks_added_changed_removed_per_tab() -> None:
    tracker = DeltaSnapshotTracker()
    initial = _sample_nodes()

    # First call produces a full baseline even when only_changed=True
    base = tracker.record("tab-a", "https://app.example/form", "Form", initial, only_changed=True)
    assert base.is_delta is False
    assert base.revision == 1
    assert base.total_elements == 4
    assert len(base.to_dict()["elements"]) == 4
    assert "summary" not in base.to_dict()

    # Identical state produces an empty delta
    unchanged = tracker.record(
        "tab-a", "https://app.example/form", "Form", initial, only_changed=True
    )
    assert unchanged.is_delta is True
    assert unchanged.revision == 2
    assert unchanged.added == ()
    assert unchanged.changed == ()
    assert unchanged.removed == ()
    assert "elements" not in unchanged.to_dict()
    assert unchanged.to_dict()["summary"] == {"added": 0, "changed": 0, "removed": 0}

    # Mutate #email, remove #hidden-link, add #toast-close
    updated = [
        ElementNode.from_raw(
            {
                "key": "#email",
                "tag": "input",
                "role": "textbox",
                "name": "Work email",
                "selector": "#email",
                "input_type": "email",
                "value": "ada@example.test",
                "visible": True,
            }
        ),
        initial[1],
        initial[2],
        ElementNode.from_raw(
            {
                "key": "#toast-close",
                "tag": "button",
                "role": "button",
                "name": "Dismiss notice",
                "selector": "#toast-close",
                "visible": True,
            }
        ),
    ]
    diff = tracker.record(
        "tab-a", "https://app.example/form", "Form Updated", updated, only_changed=True
    )
    assert diff.is_delta is True
    assert diff.to_dict()["summary"] == {"added": 1, "changed": 1, "removed": 1}
    assert diff.title_changed is True
    assert diff.url_changed is False
    assert [n["key"] for n in diff.added] == ["#toast-close"]
    assert diff.removed == ("#hidden-link",)
    assert len(diff.changed) == 1
    assert diff.changed[0]["key"] == "#email"
    assert diff.changed[0]["changes"]["value"] == {"from": "", "to": "ada@example.test"}

    # Independent tab-b has its own baseline
    tab_b = tracker.record(
        "tab-b", "https://app.example/other", "Other", initial[:1], only_changed=True
    )
    assert tab_b.is_delta is False
    assert tracker.tracked_tabs() == ["tab-a", "tab-b"]

    tracker.reset("tab-a")
    assert tracker.tracked_tabs() == ["tab-b"]


def test_find_elements_ranks_and_filters() -> None:
    nodes = _sample_nodes()

    # Exact / prefix query match
    email_hits = find_elements(nodes, query="Work email")
    assert len(email_hits) == 1
    assert email_hits[0]["selector"] == "#email"

    # Role filter
    buttons = find_elements(nodes, role="button")
    assert [b["selector"] for b in buttons] == ["#save-btn"]

    # Hidden nodes excluded by default, included when visible_only=False
    assert find_elements(nodes, query="Hidden link", visible_only=True) == []
    hidden_hits = find_elements(nodes, query="Hidden link", visible_only=False)
    assert [h["selector"] for h in hidden_hits] == ["#hidden-link"]

    # Limit cap
    top_one = find_elements(nodes, tag="input", limit=1)
    assert len(top_one) == 1
