"""The refusal for a project whose stored data cannot be read."""

from __future__ import annotations

from podcast_mcp.util.coded_error import CodedError


class ProjectUnreadableError(CodedError, ValueError):
    """The project file, or data it refers to, exists but is damaged or incomplete."""

    code = "project_unreadable"
