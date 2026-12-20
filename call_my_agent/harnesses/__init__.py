"""Explicitly registered local integrations. No third-party plugin discovery."""

from .base import DirectHarness, Harness, HarnessRegistry
from .mcp import MCP
from .orca import Orca

__all__ = ["BUILTINS", "MCP", "DirectHarness", "Harness", "HarnessRegistry", "Orca"]

BUILTINS = HarnessRegistry(MCP(), Orca())
