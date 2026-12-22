from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar

import typer

from podcast_mcp.util.progress import (
    NullProgress,
    ProgressReporter,
    bind_progress,
    default_progress_enabled,
    make_progress_reporter,
)

# Per context, not per process: a Studio runs several handed-off commands at once, each in
# its own thread (#1733), and one command's reporter must not replace another's.
_reporter: ContextVar[ProgressReporter | None] = ContextVar("cli_reporter", default=None)
_prompts_allowed: ContextVar[bool] = ContextVar("cli_prompts_allowed", default=True)


@contextmanager
def cli_session(
    *, progress: bool | None = None, json_progress: bool = False, no_input: bool = False
) -> Iterator[ProgressReporter]:
    enabled = default_progress_enabled() if progress is None else progress
    reporter = make_progress_reporter(enabled=enabled, json_mode=json_progress)
    prompts = _prompts_allowed.set(not (no_input or json_progress))
    own = _reporter.set(reporter)
    from podcast_mcp.services.media import announcing_restores

    announce: AbstractContextManager[None] = nullcontext()
    if enabled and not json_progress:
        announce = announcing_restores(lambda line: typer.echo(line, err=True))
    try:
        with bind_progress(reporter), announce:
            yield reporter
    finally:
        _reporter.reset(own)
        _prompts_allowed.reset(prompts)
        if hasattr(reporter, "close"):
            reporter.close()


def prompts_allowed() -> bool:
    """False under ``--no-input`` and ``--json-progress``, whose stderr is for machines."""
    return _prompts_allowed.get()


def get_progress() -> ProgressReporter:
    reporter = _reporter.get()
    return NullProgress() if reporter is None else reporter
