"""Codex-hosted decision bridge for TraderHarness.

The Codex host supplies model decisions while TraderHarness remains the sole
owner of observations, tool execution, portfolio state, matching, and audit
artifacts.
"""

from traderharness.codex.client import ExternalDecisionClient
from traderharness.codex.gateway import DecisionGateway, ExternalProtocolError
from traderharness.codex.runner import CodexBacktestRunner

__all__ = [
    "CodexBacktestRunner",
    "DecisionGateway",
    "ExternalDecisionClient",
    "ExternalProtocolError",
]
