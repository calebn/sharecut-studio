from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError

from podcast_mcp.edits.program_direct import direct_full, duration_of, switch_count
from podcast_mcp.models import Director, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError

ProgramMode = Literal["auto", "manual"]
_SHAPE = ("min_shot_sec", "max_shot_sec", "interjection_sec", "lead_in_sec")


@dataclass(frozen=True)
class ProgramEditOutcome:
    changed: bool
    switch_count: int

    @property
    def summary(self) -> str:
        noun = "switch" if self.switch_count == 1 else "switches"
        return f"Director made {self.switch_count} {noun}"


def _outcome(project: EpisodeProject, before: str) -> ProgramEditOutcome:
    program = project.timeline.program
    return ProgramEditOutcome(
        changed=program.model_dump_json() != before,
        switch_count=switch_count(program.shots, duration_of(project)),
    )


def set_mode(project: EpisodeProject, mode: ProgramMode) -> ProgramEditOutcome:
    program = project.timeline.program
    before = program.model_dump_json()
    if mode == "auto" and not project.timeline.cameras:
        raise CodedValueError(
            "this project has no video, so there is no camera to direct",
            code="project_has_no_video",
        )
    enabled = mode == "auto"
    if program.director.enabled != enabled:
        program.director = program.director.model_copy(update={"enabled": enabled})
        if enabled:
            direct_full(project)
    return _outcome(project, before)


def set_params(project: EpisodeProject, changes: Mapping[str, float]) -> ProgramEditOutcome:
    if not changes:
        raise CodedValueError(
            "name at least one director setting to change", code="director_params_empty"
        )
    program = project.timeline.program
    before = program.model_dump_json()
    old = program.director
    try:
        new = Director.model_validate({**old.model_dump(), **changes})
    except ValidationError as exc:
        raise CodedValueError(str(exc), code="invalid_director_params") from exc
    if new.max_shot_sec < 2 * new.min_shot_sec:
        raise CodedValueError(
            "max_shot_sec must be at least twice min_shot_sec", code="invalid_director_params"
        )
    program.director = new
    if (
        new.enabled
        and project.timeline.cameras
        and any(getattr(old, key) != getattr(new, key) for key in _SHAPE)
    ):
        direct_full(project)
    return _outcome(project, before)
