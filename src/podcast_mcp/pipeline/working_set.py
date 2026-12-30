"""The pipeline settings an open episode is staged with."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class WorkingSet:
    """Session staging for GUI/agent shared pipeline config."""

    config: dict[str, Any] = field(default_factory=dict)
    enabled_steps: list[str] | None = None
    unattended: bool = True
    edited: bool = False
    """True once something wrote this working set (``put`` / ``apply_patches``); ``get()``'s auto-created defaults stay False."""
    defaults: dict[str, Any] = field(default_factory=dict)
    """The pipeline defaults that ``config`` differs from only where someone changed it."""
