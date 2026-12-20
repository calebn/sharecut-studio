"""Judge the host's agent-review setting under the project lock, with one rerun."""

from __future__ import annotations

import functools
from collections.abc import Callable
from copy import deepcopy
from typing import Any, TypeVar

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.policy import Gate

_R = TypeVar("_R")


class AgentReviewChanged(Exception):
    pass


def recheck_agent_review(gate: Gate, project: EpisodeProject) -> None:
    if gate.row != "host_agent":
        return
    if gate.agent_review != project.meta.agent_review:
        raise AgentReviewChanged
    if (
        gate.command_type is not None
        and gate.initial_verdict is not None
        and verdict(
            "host_agent",
            gate.command_type,
            agent_review=project.meta.agent_review,
            project=project,
        )
        is not gate.initial_verdict
    ):
        raise AgentReviewChanged


def reruns_on_review_change(submit: Callable[..., _R]) -> Callable[..., _R]:
    @functools.wraps(submit)
    def run(self: Any, command: Any, **kwargs: Any) -> _R:
        payload = deepcopy(command.payload)
        try:
            return submit(self, command, **kwargs)
        except AgentReviewChanged:
            command.payload = payload
        try:
            return submit(self, command, **kwargs)
        except AgentReviewChanged:
            raise DocumentConflictError(
                "the host changed whether agents wait for review while this command ran; "
                "send it again",
                code="agent_review_changed",
            ) from None

    return run
