"""cdp-batch-mcp: Zero-dependency, safety-first CDP batching & delta-snapshot MCP server."""

from __future__ import annotations

__version__ = "0.1.1"

from cdp_batch_mcp.batch import SUPPORTED_OPS, BatchExecutor, BatchResult
from cdp_batch_mcp.cdp import CDPError, CDPSession, CDPTarget
from cdp_batch_mcp.macros import MacroStore
from cdp_batch_mcp.mcp_server import MCPServer
from cdp_batch_mcp.safety import (
    HumanGate,
    PrivacyShield,
    SafetyDecision,
    SafetyPolicy,
    SubmitGuard,
)
from cdp_batch_mcp.snapshot import (
    DeltaSnapshot,
    DeltaSnapshotTracker,
    ElementNode,
    find_elements,
)

__all__ = [
    "BatchExecutor",
    "BatchResult",
    "CDPError",
    "CDPSession",
    "CDPTarget",
    "DeltaSnapshot",
    "DeltaSnapshotTracker",
    "ElementNode",
    "HumanGate",
    "MCPServer",
    "MacroStore",
    "PrivacyShield",
    "SUPPORTED_OPS",
    "SafetyDecision",
    "SafetyPolicy",
    "SubmitGuard",
    "__version__",
    "find_elements",
]
