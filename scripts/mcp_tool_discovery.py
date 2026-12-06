"""Shared MCP tool-name discovery for compliance / capabilities scripts."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar, cast

_F = TypeVar("_F", bound=Callable[..., Any])


def discover_mcp_tool_names() -> set[str]:
    from podcast_mcp.mcp.tools import register_all

    class FakeMcp:
        def __init__(self) -> None:
            self.tools: list[str] = []

        def tool(self, *args: Any, **kwargs: Any) -> Callable[[_F], _F]:
            def deco(fn: _F) -> _F:
                self.tools.append(fn.__name__)
                return fn

            return deco

        def add_tool(self, fn: Callable[..., Any], name: str | None = None, **kwargs: Any) -> None:
            self.tools.append(name or fn.__name__)

    fake = FakeMcp()
    register_all(cast(Any, fake))
    return set(fake.tools)
