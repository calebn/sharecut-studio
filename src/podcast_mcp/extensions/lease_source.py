"""Where the host reads the account's entitlement lease from. A provider extension supplies it."""

from __future__ import annotations

from typing import Protocol


class LeaseSource(Protocol):
    def token(self) -> str | None:
        """The stored lease, or ``None`` when nobody is signed in. Reads local state only."""
        ...
